"""WMI 调用路径回归测试：ExecMethod_ 为主、动态属性调用为降级。

背景（真机日志）：`GetObject("winmgmts:root/WMI")` 返回的是早绑定 ISWbemObject，
WMI 类的动态方法不走 IDispatch 暴露，`getattr(instance, "GetSmartFanMode")` 得到 None，
一调就 `'NoneType' object is not callable`；写入同理报 WBEM_E_INVALID_PARAMETER。
正确写法是 `Methods_` + `InParameters` + `ExecMethod_` + `Properties_("Data")`。

本文件用假 COM 对象把「调用序列」固化成断言，并验证降级链。
铁律：全部 mock，绝不触碰真实 WMI 与真实风扇档位。
"""

import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core.WmiControl import (  # noqa: E402
    CALL_PATH_DYNAMIC,
    CALL_PATH_EXEC_METHOD,
    WmiClient,
    WmiErrorKind,
)


# 构造一个不输出内容的日志器
def buildQuietLogger(name: str = "LegionRingCallPath") -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


class FakeComError(Exception):
    """模拟 pywin32 的 com_error：args[0] 是 HRESULT。"""


class FakeProperty:
    """模拟 SWbemProperty（有 Value 属性）。"""

    def __init__(self, value: object) -> None:
        self.Value: object = value
        """属性值"""


class FakeSpawnedObject:
    """模拟 SpawnInstance_ 出来的入参对象。"""

    def __init__(self, calls: list[str], properties: dict[str, FakeProperty]) -> None:
        self.calls: list[str] = calls
        """调用序列记录"""
        self.properties: dict[str, FakeProperty] = properties
        """属性表"""

    def Properties_(self, name: str) -> FakeProperty:  # noqa: N802 - 模拟 COM 方法名
        """按名字返回属性对象。"""
        self.calls.append(f"spawned.Properties_({name})")
        return self.properties[name]


class FakeOutParameters:
    """模拟 ExecMethod_ 的出参对象。"""

    def __init__(self, calls: list[str], dataValue: object) -> None:
        self.calls: list[str] = calls
        """调用序列记录"""
        self.dataValue: object = dataValue
        """Data 出参的值"""

    def Properties_(self, name: str) -> FakeProperty | None:  # noqa: N802
        """返回 Data 属性；名字不匹配时返回 None，模拟属性缺失。"""
        self.calls.append(f"outParams.Properties_({name})")
        if name != "Data" or self.dataValue is None:
            return None
        return FakeProperty(self.dataValue)


class FakeInParameters:
    """模拟 Methods_(name).InParameters。"""

    def __init__(self, calls: list[str], properties: dict[str, FakeProperty]) -> None:
        self.calls: list[str] = calls
        """调用序列记录"""
        self.properties: dict[str, FakeProperty] = properties
        """属性表"""

    def SpawnInstance_(self) -> FakeSpawnedObject:  # noqa: N802
        """生成入参实例。"""
        self.calls.append("InParameters.SpawnInstance_")
        return FakeSpawnedObject(self.calls, self.properties)


class FakeMethod:
    """模拟 Methods_(name) 返回的方法对象。"""

    def __init__(self, calls: list[str], properties: dict[str, FakeProperty]) -> None:
        self.calls: list[str] = calls
        """调用序列记录"""
        self._inParameters: FakeInParameters = FakeInParameters(calls, properties)

    @property
    def InParameters(self) -> FakeInParameters:  # noqa: N802
        """返回入参模板对象。"""
        self.calls.append("InParameters")
        return self._inParameters


class FakeGameZoneInstance:
    """模拟 LENOVO_GAMEZONE_DATA 实例。

    默认两条路径都可用；通过开关模拟各种失败组合。
    """

    def __init__(
        self,
        value: int = 3,
        calls: list[str] | None = None,
        failMethods: bool = False,
        failExecMethod: BaseException | None = None,
        dynamicValue: object = 3,
        dataPropertyMissing: bool = False,
    ) -> None:
        self.value: int = value
        """ExecMethod_ 读到的模式值"""
        self.calls: list[str] = calls if calls is not None else []
        """调用序列记录"""
        self.failMethods: bool = failMethods
        """Methods_ 是否不可用（降级到动态调用）"""
        self.failExecMethod: BaseException | None = failExecMethod
        """ExecMethod_ 抛出的异常"""
        self.dynamicValue: object = dynamicValue
        """动态属性调用返回的值"""
        self.dataPropertyMissing: bool = dataPropertyMissing
        """出参是否缺少 Data 属性"""
        self.writtenValues: list[int] = []
        """ExecMethod_ 写入过的值"""
        self.dynamicWrittenValues: list[int] = []
        """动态调用写入过的值"""

    def Methods_(self, name: str):  # noqa: N802 - 模拟 COM 方法名
        """返回方法对象，或按开关抛 AttributeError。"""
        self.calls.append(f"Methods_({name})")
        if self.failMethods:
            raise AttributeError("Methods_ unavailable")
        properties: dict[str, FakeProperty] = {"Data": FakeProperty(None)}
        return FakeMethod(self.calls, properties)

    def ExecMethod_(self, name: str, inParams=None):  # noqa: N802
        """执行方法：Get* 返回出参对象，Set* 记录写入值。"""
        self.calls.append(f"ExecMethod_({name})")
        if self.failExecMethod is not None:
            raise self.failExecMethod
        if name.startswith("Set"):
            dataValue = inParams.properties["Data"].Value if inParams is not None else None
            self.writtenValues.append(int(dataValue) if dataValue is not None else -1)
            return None
        return FakeOutParameters(self.calls, None if self.dataPropertyMissing else self.value)

    def GetSmartFanMode(self):  # noqa: N802 - 动态调用路径
        """动态属性调用路径。"""
        self.calls.append("getattr(GetSmartFanMode)()")
        return self.dynamicValue

    def GetThermalMode(self):  # noqa: N802
        """动态属性调用路径。"""
        self.calls.append("getattr(GetThermalMode)()")
        return self.dynamicValue

    def GetVersion(self):  # noqa: N802
        """动态属性调用路径。"""
        self.calls.append("getattr(GetVersion)()")
        return 17

    def SetSmartFanMode(self, value: int):  # noqa: N802 - 动态调用路径
        """动态写入路径。"""
        self.calls.append(f"getattr(SetSmartFanMode)({value})")
        self.dynamicWrittenValues.append(int(value))


class FakeSession:
    """模拟 winmgmts:root/WMI 服务对象。"""

    def __init__(self, instance: FakeGameZoneInstance) -> None:
        self.instance: FakeGameZoneInstance = instance

    def ExecQuery(self, query: str):  # noqa: N802
        """返回唯一实例。"""
        del query
        return [self.instance]


class TestWmiCallPath(unittest.TestCase):
    """ExecMethod_ 主路径与动态调用降级链。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger()

    def buildClient(self, instance: FakeGameZoneInstance) -> WmiClient:
        """用假会话构造客户端。"""
        session = FakeSession(instance)
        return WmiClient(self.logger, sessionFactory=lambda: session)

    def testReadUsesExecMethodAndReportsCallPath(self) -> None:
        """读取必须走 ExecMethod_ + Properties_("Data")，并记录调用序列。"""
        instance = FakeGameZoneInstance(value=3)
        client = self.buildClient(instance)
        result = client.readSmartFanMode()

        self.assertTrue(result.isOk)
        self.assertEqual(result.value, 3)
        self.assertEqual(result.callPath, CALL_PATH_EXEC_METHOD)
        self.assertEqual(
            instance.calls,
            [
                "Methods_(GetSmartFanMode)",
                "InParameters",
                "InParameters.SpawnInstance_",
                "ExecMethod_(GetSmartFanMode)",
                "outParams.Properties_(Data)",
            ],
            "ExecMethod_ 调用序列不正确",
        )

    def testWritePutsTargetValueIntoDataThenExecMethod(self) -> None:
        """写入必须先把目标值写进 InParameters.Data，再 ExecMethod_。"""
        instance = FakeGameZoneInstance()
        client = self.buildClient(instance)
        result = client.writeSmartFanMode(224)

        self.assertTrue(result.isOk)
        self.assertEqual(result.callPath, CALL_PATH_EXEC_METHOD)
        self.assertEqual(instance.writtenValues, [224], "Data 没有被赋成目标档位")
        self.assertEqual(instance.dynamicWrittenValues, [], "不应回落到动态写入")
        self.assertEqual(
            instance.calls,
            [
                "Methods_(SetSmartFanMode)",
                "InParameters",
                "InParameters.SpawnInstance_",
                "spawned.Properties_(Data)",
                "ExecMethod_(SetSmartFanMode)",
            ],
            "ExecMethod_ 写入序列不正确",
        )

    def testWriteRejectsValuesOutsideWhitelist(self) -> None:
        """白名单外的写入值必须在触碰 COM 之前被拒绝。

        1.3.1 安全加固：config.json 是明文，4/255/99999 之类的值绝不能
        一路走到 SetSmartFanMode 这个 BIOS 级接口。
        """
        for illegal in (4, 255, 99999, -1, 0):
            with self.subTest(value=illegal):
                instance = FakeGameZoneInstance()
                client = self.buildClient(instance)
                result = client.writeSmartFanMode(illegal)

                self.assertFalse(result.isOk)
                self.assertEqual(result.errorKind, WmiErrorKind.ERROR)
                self.assertIn("非法档位值", result.message)
                self.assertEqual(instance.calls, [], "非法值不该触发任何 COM 调用")
                self.assertEqual(instance.writtenValues, [])
                self.assertEqual(instance.dynamicWrittenValues, [])

    def testReadFallsBackToDynamicCallWhenMethodsUnavailable(self) -> None:
        """Methods_ 不可用（AttributeError）时降级到动态调用并标记路径。"""
        instance = FakeGameZoneInstance(dynamicValue=4, failMethods=True)
        client = self.buildClient(instance)
        result = client.readSmartFanMode()

        self.assertTrue(result.isOk)
        self.assertEqual(result.value, 4)
        self.assertEqual(result.callPath, CALL_PATH_DYNAMIC)
        self.assertIn("getattr(GetSmartFanMode)()", instance.calls)

    def testWriteFallsBackToDynamicCallWhenMethodsUnavailable(self) -> None:
        """写路径同样要有降级：Methods_ 不可用时用动态调用。"""
        instance = FakeGameZoneInstance(failMethods=True)
        client = self.buildClient(instance)
        result = client.writeSmartFanMode(1)

        self.assertTrue(result.isOk)
        self.assertEqual(result.callPath, CALL_PATH_DYNAMIC)
        self.assertEqual(instance.dynamicWrittenValues, [1])
        self.assertEqual(instance.writtenValues, [])

    def testMissingDataPropertyFallsBackThenFailsGracefully(self) -> None:
        """出参缺 Data 属性且动态调用也不可用时，返回错误而不抛异常。"""
        instance = FakeGameZoneInstance(dataPropertyMissing=True, failMethods=True)
        instance.dynamicValue = None
        client = self.buildClient(instance)
        result = client.readSmartFanMode()

        self.assertFalse(result.isOk)
        self.assertIs(result.errorKind, WmiErrorKind.ERROR)
        self.assertIn("ExecMethod_", result.message)

    def testBothPathsFailClassifiesDeniedFromHresult(self) -> None:
        """两条路径都失败时，用带 HRESULT 的异常分类（拒绝访问）。

        真实场景：ExecMethod_ 抛 WBEM_E_ACCESS_DENIED，动态调用又不返回可用值。
        """
        denied = FakeComError(-2147217405, "OLE error 0x80041003")
        instance = FakeGameZoneInstance(failExecMethod=denied)
        instance.dynamicValue = None
        client = self.buildClient(instance)
        result = client.readSmartFanMode()

        self.assertFalse(result.isOk)
        self.assertIs(result.errorKind, WmiErrorKind.DENIED)

    def testWriteFailureReportsBothPathsMessage(self) -> None:
        """写失败结果里要能看到两条路径各自的失败原因，便于排查。"""
        instance = FakeGameZoneInstance(failMethods=True)
        instance.SetSmartFanMode = None  # type: ignore[assignment] - 模拟属性为 None
        client = self.buildClient(instance)
        result = client.writeSmartFanMode(2)

        self.assertFalse(result.isOk)
        self.assertIn("ExecMethod_", result.message)
        self.assertIn("动态调用", result.message)

    def testThermalAndVersionUseSamePath(self) -> None:
        """GetThermalMode / GetVersion 与主路径一致。"""
        instance = FakeGameZoneInstance(value=2)
        client = self.buildClient(instance)
        self.assertEqual(client.readThermalMode().callPath, CALL_PATH_EXEC_METHOD)
        self.assertEqual(client.readThermalMode().value, 2)
        self.assertEqual(client.readVersion().callPath, CALL_PATH_EXEC_METHOD)


class FakeProbeClient:
    """给 --probe 用的假 WmiClient。"""

    def __init__(self, logger: logging.Logger, readValue: int = 2, failRead: bool = False) -> None:
        self.logger: logging.Logger = logger
        """日志器"""
        self.readValue: int = readValue
        """读取返回值"""
        self.failRead: bool = failRead
        """是否让读取失败"""
        self.writtenValues: list[int] = []
        """写入记录（用于断言 --probe 只做原值回写）"""
        self.adoptCalls: int = 0
        """adoptInstance 调用次数"""

    def createDefaultSession(self):
        """返回假服务对象。"""
        return FakeSession(FakeGameZoneInstance())

    def adoptInstance(self, instance, session=None) -> None:
        """记录注入调用。"""
        self.adoptCalls += 1

    def execMethodRead(self, instance, methodName: str):
        """假读取：--probe 里用于打印 [B] 路径。"""
        if self.failRead:
            raise RuntimeError("fake fail")
        return self.readValue

    def _buildResult(self, name: str):
        from core.WmiControl import WmiReadResult

        if self.failRead:
            return WmiReadResult(
                value=None, errorKind=WmiErrorKind.ERROR, message=f"{name} fake fail"
            )
        return WmiReadResult(
            value=self.readValue, errorKind=WmiErrorKind.OK, callPath=CALL_PATH_EXEC_METHOD
        )

    def readVersion(self):
        """假 GetVersion。"""
        return self._buildResult("GetVersion")

    def readThermalMode(self):
        """假 GetThermalMode。"""
        return self._buildResult("GetThermalMode")

    def readSmartFanMode(self):
        """假 GetSmartFanMode。"""
        return self._buildResult("GetSmartFanMode")

    def writeSmartFanMode(self, value: int):
        """假写入：记录值。"""
        from core.WmiControl import WmiWriteResult

        self.writtenValues.append(int(value))
        return WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK, callPath=CALL_PATH_EXEC_METHOD)

    def invalidate(self) -> None:
        """与真实客户端保持同样的接口（runProbe 的 finally 会调用）。"""
        self.invalidateCalls = getattr(self, "invalidateCalls", 0) + 1


class TestProbeMode(unittest.TestCase):
    """--probe 诊断模式的退出码与「绝不盲写」约束。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingProbeTest")
        self.tempDir = tempfile.TemporaryDirectory()
        self.baseDir: Path = Path(self.tempDir.name)

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def runProbeWith(self, fakeClient: FakeProbeClient) -> int:
        """用假客户端跑一次 runProbe，返回退出码（屏蔽控制台输出）。"""
        import core.Probe as probeModule

        with mock.patch.object(probeModule, "WmiClient", lambda logger: fakeClient), mock.patch.object(
            probeModule, "ensureConsole", lambda: None
        ), mock.patch.object(probeModule, "initializeCom", lambda: None), mock.patch.object(
            probeModule, "uninitializeCom", lambda: None
        ), mock.patch("builtins.print"):
            return probeModule.runProbe(self.baseDir)

    def testProbeWritesBackSameValueOnly(self) -> None:
        """诊断成功时只做「原值回写」，退出码 0。"""
        fakeClient = FakeProbeClient(self.logger, readValue=2)
        exitCode: int = self.runProbeWith(fakeClient)
        self.assertEqual(exitCode, 0)
        self.assertEqual(fakeClient.writtenValues, [2], "回写值必须等于读到的当前值")

    def testProbeSkipsWriteWhenReadFails(self) -> None:
        """读不到当前值时跳过写入（绝不盲写），返回非 0。"""
        fakeClient = FakeProbeClient(self.logger, failRead=True)
        exitCode: int = self.runProbeWith(fakeClient)
        self.assertEqual(exitCode, 3)
        self.assertEqual(fakeClient.writtenValues, [], "读失败时不允许任何写入")

    def testProbeWritesLogFile(self) -> None:
        """诊断结束后要落下 probe.log 便于对比。"""
        fakeClient = FakeProbeClient(self.logger, readValue=2)
        self.runProbeWith(fakeClient)
        logPath: Path = self.baseDir / "probe.log"
        self.assertTrue(logPath.exists(), "没有生成 probe.log")
        content: str = logPath.read_text(encoding="utf-8")
        self.assertIn("GetSmartFanMode", content)
        self.assertIn("原值回写", content)


if __name__ == "__main__":
    unittest.main()
