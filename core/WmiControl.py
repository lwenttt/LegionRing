"""WMI 封装：通过 root\\WMI 的 LENOVO_GAMEZONE_DATA 读写性能模式。

约定：本模块不含 Qt 代码，所有方法都必须在已完成 COM 初始化的线程内调用。
调用方（WmiService）负责把调用搬到工作线程并做超时保护。
"""

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from .ModeModel import ALLOWED_SET_VALUES

try:  # pywin32 缺失时模块仍可导入，便于纯逻辑单元测试在无 COM 环境运行
    import pythoncom
    import pywintypes
    import win32com.client

    IS_PYWIN32_AVAILABLE: bool = True
except ImportError:  # pragma: no cover - 只有缺 pywin32 的环境才会走到
    pythoncom = None  # type: ignore[assignment]
    pywintypes = None  # type: ignore[assignment]
    win32com = None  # type: ignore[assignment]
    IS_PYWIN32_AVAILABLE = False

WMI_NAMESPACE: str = "winmgmts:root/WMI"
GAMEZONE_CLASS_NAME: str = "LENOVO_GAMEZONE_DATA"

# 两种 WMI 调用路径，用于日志与 --probe 输出定位
CALL_PATH_EXEC_METHOD: str = "ExecMethod_"
CALL_PATH_DYNAMIC: str = "动态调用"

# 已知的"拒绝访问"HRESULT：E_ACCESSDENIED、WBEM_E_ACCESS_DENIED
DENIED_HRESULTS: frozenset[int] = frozenset({0x80070005, 0x80041003})
# WBEM_E_NOT_FOUND / WBEM_E_INVALID_CLASS：说明机型不支持该类
UNAVAILABLE_HRESULTS: frozenset[int] = frozenset({0x80041002, 0x80041010})


class WmiErrorKind(str, Enum):
    """WMI 调用结果分类，供 UI 决定显示灰环还是保留原状态。"""

    OK = "ok"
    DENIED = "denied"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


@dataclass
class WmiReadResult:
    """一次读取的结果。"""

    value: int | None = None
    """读到的原始整数值，失败时为 None"""
    errorKind: WmiErrorKind = WmiErrorKind.OK
    """失败分类"""
    message: str = ""
    """可读的失败原因，用于日志与悬停提示"""
    callPath: str = ""
    """实际生效的调用路径：ExecMethod_ / 动态调用，供 --probe 与日志排查"""
    rawValue: Any = field(default=None, repr=False)
    """COM 返回的原始对象，仅用于排查"""

    @property
    def isOk(self) -> bool:
        """是否为成功读取。"""
        return self.errorKind is WmiErrorKind.OK and self.value is not None


@dataclass
class WmiWriteResult:
    """一次写入的结果。"""

    isOk: bool = False
    """是否写入成功"""
    errorKind: WmiErrorKind = WmiErrorKind.OK
    """失败分类"""
    message: str = ""
    """可读的失败原因"""
    callPath: str = ""
    """实际生效的调用路径：ExecMethod_ / 动态调用"""


# 把 COM 异常翻译成结果分类
def classifyComError(error: BaseException) -> WmiErrorKind:
    """按 HRESULT 判定异常属于拒绝访问、类不可用还是普通错误。

    Args:
        error: 捕获到的异常对象。

    Returns:
        对应的 WmiErrorKind。
    """
    hresult: int = 0
    args: tuple[Any, ...] = getattr(error, "args", ()) or ()
    if args and isinstance(args[0], int):
        hresult = args[0] & 0xFFFFFFFF
    if hresult in DENIED_HRESULTS:
        return WmiErrorKind.DENIED
    if hresult in UNAVAILABLE_HRESULTS:
        return WmiErrorKind.UNAVAILABLE
    text: str = str(error).lower()
    if "access" in text and "denied" in text:
        return WmiErrorKind.DENIED
    if "拒绝访问" in text or "权限" in text:
        return WmiErrorKind.DENIED
    return WmiErrorKind.ERROR


# 从 COM 方法返回值里抽取整型 Data 字段
def extractIntData(rawValue: Any) -> int | None:
    """把 pywin32 的多种返回形态统一成整数。

    pywin32 对带 [out] 参数的方法可能返回裸 int、单元素元组，
    或带 .Data 属性的对象，这里逐一兼容。
    """
    if rawValue is None:
        return None
    if isinstance(rawValue, bool):
        return int(rawValue)
    if isinstance(rawValue, int):
        return rawValue
    if isinstance(rawValue, (tuple, list)):
        for item in rawValue:
            extracted: int | None = extractIntData(item)
            if extracted is not None:
                return extracted
        return None
    for attributeName in ("Data", "data", "Value", "value"):
        if hasattr(rawValue, attributeName):
            nested: Any = getattr(rawValue, attributeName)
            if nested is rawValue:
                continue
            extracted = extractIntData(nested)
            if extracted is not None:
                return extracted
    return None


class WmiClient:
    """LENOVO_GAMEZONE_DATA 的薄封装：只做 COM 调用，不做线程与超时管理。

    属性：
        logger          外部注入的日志器
        sessionFactory  创建 WMI 服务对象的工厂，默认 GetObject("winmgmts:root/WMI")
    """

    def __init__(
        self,
        logger: logging.Logger,
        sessionFactory: Callable[[], Any] | None = None,
    ) -> None:
        self.logger: logging.Logger = logger
        """日志器"""
        self.sessionFactory: Callable[[], Any] = sessionFactory or self.createDefaultSession
        """WMI 服务对象工厂，单元测试可注入假实现"""
        # type: 惰性缓存的 WMI 实例对象
        self._instance: Any = None
        """缓存的 LENOVO_GAMEZONE_DATA 实例"""
        self._session: Any = None
        """缓存的 WMI 服务对象"""

    # 用默认方式连接 root\WMI 命名空间
    def createDefaultSession(self) -> Any:
        """通过 win32com 连接 root\\WMI。

        Raises:
            RuntimeError: 当前环境没有 pywin32。
        """
        if not IS_PYWIN32_AVAILABLE or win32com is None:
            raise RuntimeError("pywin32 不可用，无法访问 WMI")
        return win32com.client.GetObject(WMI_NAMESPACE)

    # 清空缓存的 COM 对象
    def invalidate(self) -> None:
        """丢弃缓存的实例与服务对象，下次调用重新连接。"""
        self._instance = None
        self._session = None

    # 注入已取得的实例与会话（供 --probe 复用一次查询结果）
    def adoptInstance(self, instance: Any, session: Any = None) -> None:
        """把外部已取到的实例挂进客户端，避免重复查询。"""
        self._instance = instance
        if session is not None:
            self._session = session

    # 获取（并缓存）LENOVO_GAMEZONE_DATA 实例
    def getInstance(self) -> Any:
        """返回 LENOVO_GAMEZONE_DATA 的实例对象。

        优先用 ExecQuery 取第一条实例，失败时退回属性访问方式。
        两种方式都失败时，优先抛出带 HRESULT 的那个异常，保证上层能识别
        "拒绝访问"而不是当成普通错误。

        Raises:
            BaseException: 原始的 COM 异常（若可用），否则 RuntimeError。
        """
        if self._instance is not None:
            return self._instance

        # 步骤 1：首次调用时建立服务连接
        if self._session is None:
            self._session = self.sessionFactory()

        # 步骤 2：优先走 ExecQuery 枚举实例
        firstError: BaseException | None = None
        try:
            instances: Any = self._session.ExecQuery(f"SELECT * FROM {GAMEZONE_CLASS_NAME}")
            for instance in instances:
                self._instance = instance
                self.logger.debug("已获取 %s 实例", GAMEZONE_CLASS_NAME)
                return self._instance
        except Exception as exc:  # noqa: BLE001 - COM 异常类型不确定，统一兜住后降级
            firstError = exc
            self.logger.debug("ExecQuery 获取实例失败，尝试属性方式：%s", exc)

        # 步骤 3：退回类属性方式，兼容返回列表或直接返回实例的情况
        try:
            holder: Any = getattr(self._session, GAMEZONE_CLASS_NAME)
            if isinstance(holder, (list, tuple)):
                if not holder:
                    raise RuntimeError(f"{GAMEZONE_CLASS_NAME} 实例列表为空")
                self._instance = holder[0]
            else:
                self._instance = holder
            self.logger.debug("已通过属性方式获取 %s", GAMEZONE_CLASS_NAME)
            return self._instance
        except Exception as attributeError:  # noqa: BLE001
            # 步骤 4：ExecQuery 的异常带 HRESULT（可能是拒绝访问），优先上抛它
            if firstError is not None and self._hasHresult(firstError):
                raise firstError from attributeError
            raise RuntimeError(f"无法获取 {GAMEZONE_CLASS_NAME} 实例：{attributeError}") from attributeError

    # 判断异常是否带 HRESULT（pywin32 的 com_error 第一个参数是整数）
    def _hasHresult(self, error: BaseException | None) -> bool:
        """异常首参为整数时视为带 HRESULT。"""
        if error is None:
            return False
        args: tuple[Any, ...] = getattr(error, "args", ()) or ()
        return bool(args) and isinstance(args[0], int)

    # 内部通用读取实现
    def _readMethod(self, methodName: str) -> WmiReadResult:
        """调用一个只有出参 Data 的 Get* 方法。

        调用顺序（真机实测得出）：
            1. ExecMethod_ —— GetObject("winmgmts:root/WMI") 返回的是早绑定
               ISWbemObject，WMI 类动态方法不会通过 IDispatch 暴露，
               只有 ExecMethod_ 这条标准路径稳定可用；
            2. 动态属性调用 —— 保留作降级，兼容别的机型/绑定方式。

        Args:
            methodName: 例如 GetSmartFanMode。

        Returns:
            WmiReadResult。任何异常都被翻译成失败结果，不向外抛。
        """
        try:
            instance: Any = self.getInstance()
        except Exception as exc:  # noqa: BLE001
            self.invalidate()
            kind: WmiErrorKind = classifyComError(exc)
            message: str = f"{methodName} 调用失败：{exc}"
            self.logger.debug(message)
            return WmiReadResult(value=None, errorKind=kind, message=message)

        execError: BaseException | None = None
        # 步骤 1：首选 ExecMethod_ + InParameters + outParams.Properties_("Data")
        try:
            value: int | None = self.execMethodRead(instance, methodName)
            if value is not None:
                self.logger.debug("%s 读到 %d（%s）", methodName, value, CALL_PATH_EXEC_METHOD)
                return WmiReadResult(
                    value=value,
                    errorKind=WmiErrorKind.OK,
                    callPath=CALL_PATH_EXEC_METHOD,
                )
            execError = RuntimeError(f"{methodName} 的 Data 出参为空")
        except Exception as exc:  # noqa: BLE001
            execError = exc
            self.logger.debug("%s 的 ExecMethod_ 失败，尝试动态调用：%s", methodName, exc)

        # 步骤 2：降级为动态属性调用
        dynamicError: BaseException | None = None
        try:
            member: Any = getattr(instance, methodName, None)
            if member is None:
                raise RuntimeError(f"{methodName} 不是可调用属性（返回 None）")
            rawValue: Any = member()
            value = extractIntData(rawValue)
            if value is None:
                raise RuntimeError(f"{methodName} 返回无法解析的值：{rawValue!r}")
            self.logger.debug("%s 读到 %d（%s）", methodName, value, CALL_PATH_DYNAMIC)
            return WmiReadResult(
                value=value,
                errorKind=WmiErrorKind.OK,
                callPath=CALL_PATH_DYNAMIC,
            )
        except Exception as exc:  # noqa: BLE001
            dynamicError = exc

        # 步骤 3：两条路径都失败，优先用带 HRESULT 的异常来分类
        self.invalidate()
        chosenError: BaseException = (
            execError if self._hasHresult(execError) else (dynamicError or execError)
        )
        if chosenError is None:  # pragma: no cover - 理论不可达
            chosenError = RuntimeError(f"{methodName} 调用失败")
        kind = classifyComError(chosenError)
        message = (
            f"{methodName} 调用失败："
            f"ExecMethod_ 路径={execError}；动态调用路径={dynamicError}"
        )
        self.logger.debug(message)
        return WmiReadResult(value=None, errorKind=kind, message=message)

    # 用 ExecMethod_ 读取带出参 Data 的方法
    def execMethodRead(self, instance: Any, methodName: str) -> int | None:
        """按 WMI 标准写法读取出参 Data。

        Args:
            instance: LENOVO_GAMEZONE_DATA 实例。
            methodName: Get* 方法名。

        Returns:
            出参 Data 的整数值；无法解析时返回 None。

        Raises:
            RuntimeError: Methods_ / InParameters / ExecMethod_ 任一步不可用。
            Exception: COM 自身抛出的异常原样上抛，供上层按 HRESULT 分类。
        """
        method: Any = instance.Methods_(methodName)
        if method is None:
            raise RuntimeError(f"Methods_({methodName}) 返回 None")
        inParameters: Any = method.InParameters
        spawned: Any = inParameters.SpawnInstance_() if inParameters is not None else None
        if spawned is not None:
            outParameters: Any = instance.ExecMethod_(methodName, spawned)
        else:
            outParameters = instance.ExecMethod_(methodName)
        if outParameters is None:
            raise RuntimeError(f"ExecMethod_({methodName}) 未返回出参对象")
        dataProperty: Any = outParameters.Properties_("Data")
        if dataProperty is None:
            raise RuntimeError(f"出参对象没有 Data 属性（{methodName}）")
        return extractIntData(dataProperty.Value)

    # 用 ExecMethod_ 写入带入参 Data 的方法
    def execMethodWrite(self, instance: Any, methodName: str, value: int) -> None:
        """按 WMI 标准写法写 InParameters.Properties_("Data").Value。

        Args:
            instance: LENOVO_GAMEZONE_DATA 实例。
            methodName: Set* 方法名。
            value: 要写入的整数。

        Raises:
            RuntimeError: Methods_ / InParameters / SpawnInstance_ 不可用。
            ValueError: SetSmartFanMode 收到白名单之外的写入值。
            Exception: COM 自身抛出的异常原样上抛。
        """
        # 写入链的最后一道关口：SetSmartFanMode 只接受真机实测可写的四个值。
        # 即便配置被篡改、或上层绕过 valueForMode，也在这里拦住。
        if methodName == "SetSmartFanMode" and int(value) not in ALLOWED_SET_VALUES:
            raise ValueError(
                f"拒绝写入非法档位值 {value}，只允许 {sorted(ALLOWED_SET_VALUES)}"
            )
        method: Any = instance.Methods_(methodName)
        if method is None:
            raise RuntimeError(f"Methods_({methodName}) 返回 None")
        inParameters: Any = method.InParameters
        if inParameters is None:
            raise RuntimeError(f"{methodName} 没有 InParameters，无法写入参数")
        spawned: Any = inParameters.SpawnInstance_()
        if spawned is None:
            raise RuntimeError(f"{methodName} SpawnInstance_ 返回 None")
        dataProperty: Any = spawned.Properties_("Data")
        if dataProperty is None:
            raise RuntimeError(f"{methodName} 的入参没有 Data 属性")
        dataProperty.Value = int(value)
        instance.ExecMethod_(methodName, spawned)

    # 读取当前性能模式
    def readSmartFanMode(self) -> WmiReadResult:
        """调用 GetSmartFanMode 读取模式原始值。"""
        return self._readMethod("GetSmartFanMode")

    # 读取热管理模式的原始值（仅用于日志）
    def readThermalMode(self) -> WmiReadResult:
        """调用 GetThermalMode 读取热管理模式原始值。"""
        return self._readMethod("GetThermalMode")

    # 读取接口版本号（仅用于日志）
    def readVersion(self) -> WmiReadResult:
        """调用 GetVersion 读取接口版本号。"""
        return self._readMethod("GetVersion")

    # 写入性能模式
    def writeSmartFanMode(self, value: int) -> WmiWriteResult:
        """调用 SetSmartFanMode 设置模式。

        与读取一样，优先走 ExecMethod_（早绑定对象唯一可靠的写法），
        失败再降级到动态属性调用。

        Args:
            value: 写入的整数，只允许 1/2/3/224（安静/均衡/野兽/自定义）。

        Returns:
            WmiWriteResult。该方法没有有意义的返回值，只校验是否抛异常。
        """
        # 步骤 0：白名单硬校验。config.json 是可被本地改写的明文，绝不能让
        # 任意非负整数一路走到 SetSmartFanMode 这个 BIOS 级接口。
        try:
            normalizedValue: int = int(value)
        except (TypeError, ValueError):
            normalizedValue = -1
        if normalizedValue not in ALLOWED_SET_VALUES:
            message = (
                f"拒绝写入非法档位值 {value!r}，只允许 {sorted(ALLOWED_SET_VALUES)}"
            )
            self.logger.warning(message)
            return WmiWriteResult(
                isOk=False, errorKind=WmiErrorKind.ERROR, message=message
            )

        try:
            instance: Any = self.getInstance()
        except Exception as exc:  # noqa: BLE001
            self.invalidate()
            kind: WmiErrorKind = classifyComError(exc)
            message = f"SetSmartFanMode({value}) 失败：{exc}"
            self.logger.warning(message)
            return WmiWriteResult(isOk=False, errorKind=kind, message=message)

        execError: BaseException | None = None
        # 步骤 1：首选 ExecMethod_
        try:
            self.execMethodWrite(instance, "SetSmartFanMode", int(value))
            self.logger.debug(
                "SetSmartFanMode(%d) 已下发（%s）", value, CALL_PATH_EXEC_METHOD
            )
            return WmiWriteResult(
                isOk=True, errorKind=WmiErrorKind.OK, callPath=CALL_PATH_EXEC_METHOD
            )
        except Exception as exc:  # noqa: BLE001
            execError = exc
            self.logger.debug("ExecMethod_ 写入失败，尝试动态调用：%s", exc)

        # 步骤 2：降级动态属性调用
        dynamicError: BaseException | None = None
        try:
            member: Any = getattr(instance, "SetSmartFanMode", None)
            if member is None:
                raise RuntimeError("SetSmartFanMode 不是可调用属性（返回 None）")
            member(int(value))
            self.logger.debug("SetSmartFanMode(%d) 已下发（%s）", value, CALL_PATH_DYNAMIC)
            return WmiWriteResult(
                isOk=True, errorKind=WmiErrorKind.OK, callPath=CALL_PATH_DYNAMIC
            )
        except Exception as exc:  # noqa: BLE001
            dynamicError = exc

        # 步骤 3：两条路径都失败，优先用带 HRESULT 的异常分类
        self.invalidate()
        chosenError: BaseException = (
            execError if self._hasHresult(execError) else (dynamicError or execError)
        )
        if chosenError is None:  # pragma: no cover - 理论不可达
            chosenError = RuntimeError("SetSmartFanMode 调用失败")
        kind = classifyComError(chosenError)
        message = (
            f"SetSmartFanMode({value}) 失败："
            f"ExecMethod_ 路径={execError}；动态调用路径={dynamicError}"
        )
        self.logger.warning(message)
        return WmiWriteResult(isOk=False, errorKind=kind, message=message)


# 在当前线程完成 COM 初始化
def initializeCom() -> None:
    """对调用线程执行 CoInitialize，重复调用是安全的。"""
    if not IS_PYWIN32_AVAILABLE or pythoncom is None:
        return
    try:
        pythoncom.CoInitialize()
    except Exception as exc:  # noqa: BLE001 - 已初始化等异常可以忽略
        logging.getLogger("LegionRing").debug("CoInitialize 忽略异常：%s", exc)


# 在当前线程释放 COM
def uninitializeCom() -> None:
    """对调用线程执行 CoUninitialize，异常直接忽略。"""
    if not IS_PYWIN32_AVAILABLE or pythoncom is None:
        return
    try:
        pythoncom.CoUninitialize()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("LegionRing").debug("CoUninitialize 忽略异常：%s", exc)
