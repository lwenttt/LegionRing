"""开机自启管理：优先计划任务（最高权限），失败回退注册表 Run 键。

注意：只有在用户点击菜单时才调用，程序启动过程绝不自动创建计划任务
（唯一的例外是「自愈」：任务已存在但设置不对时，管理员权限下静默重建一次，见
`AutoStartManager.repairTaskSettings`）。

计划任务改用 **XML 模板** 创建（`schtasks /Create /XML`）：命令行参数拿不到
「电池限制」与「执行时限」这类设置，默认值在笔记本上会咬人——
`DisallowStartIfOnBatteries=True` 用电池开机根本不启动、`StopIfGoingOnBatteries=True`
一拔充电器就被任务计划程序杀掉、`ExecutionTimeLimit=PT72H` 连续跑 72 小时被强制结束。
"""

import locale
import logging
import os
import subprocess
import tempfile
import winreg
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from pathlib import Path

from . import TASK_NAME
from .Paths import resolveDataDir

RUN_KEY_PATH: str = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME: str = "LegionRing"
SCHTASKS_TIMEOUT_SECONDS: int = 12
CREATE_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
TASK_XML_FILE_NAME: str = "LegionRingTask.xml"
"""历史常量：旧实现在共享 temp 里用的固定文件名，已不再使用，仅保留兼容"""
TASK_XML_ENCODING: str = "utf-16"
"""Task Scheduler 最稳妥是 UTF-16（带 BOM）"""


@dataclass
class AutoStartResult:
    """自启操作结果。"""

    isOk: bool = False
    """操作是否成功"""
    message: str = ""
    """给用户看的说明（成功或失败原因）"""
    isFallback: bool = False
    """是否走了注册表降级路径"""
    problems: list[str] = field(default_factory=list)
    """设置校验发现的问题（仅计划任务路径会用到）"""


# ---------------- 任务 XML 模板（schtasks /Create /XML） ----------------

TASK_XML_NAMESPACE: str = "http://schemas.microsoft.com/windows/2004/02/mit/task"


# 取当前用户名（DOMAIN\user 形式，取不到就只给用户名）
def resolveCurrentUser() -> str:
    """返回计划任务 Principal 用的当前用户标识。"""
    userName: str = os.environ.get("USERNAME", "").strip()
    domain: str = (os.environ.get("USERDOMAIN", "") or "").strip()
    if not userName:
        return ""
    if domain and domain.lower() not in ("", "workgroup"):
        return f"{domain}\\{userName}"
    return userName


# 在 Task 命名空间下创建子元素
def _addElement(parent: ElementTree.Element, tag: str, text: str | None = None,
                attrib: dict[str, str] | None = None) -> ElementTree.Element:
    """按 Task Scheduler 命名空间追加子元素（文本由 ElementTree 负责转义）。"""
    element = ElementTree.SubElement(parent, f"{{{TASK_XML_NAMESPACE}}}{tag}", attrib or {})
    if text is not None:
        element.text = text
    return element


# 生成计划任务 XML
def buildTaskXml(executablePath: Path, userId: str = "") -> str:
    """生成带「禁用电池限制 + 无执行时限」设置的计划任务 XML。

    元素顺序严格按 Task Scheduler XSD 的 sequence 写，否则 schtasks 会校验失败。

    Args:
        executablePath: 要启动的 exe 绝对路径（含 & 等字符会被自动转义）。
        userId: Principal 的用户标识，空则自动推断。

    Returns:
        XML 字符串（未指定编码）。
    """
    ElementTree.register_namespace("", TASK_XML_NAMESPACE)
    task = ElementTree.Element(f"{{{TASK_XML_NAMESPACE}}}Task", {"version": "1.2"})

    # 步骤 1：注册信息
    registration = _addElement(task, "RegistrationInfo")
    _addElement(registration, "Author", userId or resolveCurrentUser())
    _addElement(registration, "Description", "LegionRing 开机自启（禁用电池限制、无执行时限）")

    # 步骤 2：触发器（登录时触发；不加 Delay，等环境就绪由程序内 warm-up 负责）
    triggers = _addElement(task, "Triggers")
    logonTrigger = _addElement(triggers, "LogonTrigger")
    _addElement(logonTrigger, "Enabled", "true")

    # 步骤 3：主体（最高权限 + 交互式登录令牌）
    principals = _addElement(task, "Principals")
    principal = _addElement(principals, "Principal", attrib={"id": "Author"})
    _addElement(principal, "UserId", userId or resolveCurrentUser())
    _addElement(principal, "LogonType", "InteractiveToken")
    _addElement(principal, "RunLevel", "HighestAvailable")

    # 步骤 4：设置（顺序按 XSD sequence：电池两项 → 硬终止 → 可用即启 → 启用 → 执行时限 → 多实例）
    settings = _addElement(task, "Settings")
    _addElement(settings, "DisallowStartIfOnBatteries", "false")
    _addElement(settings, "StopIfGoingOnBatteries", "false")
    _addElement(settings, "AllowHardTerminate", "true")
    _addElement(settings, "StartWhenAvailable", "true")
    _addElement(settings, "Enabled", "true")
    _addElement(settings, "ExecutionTimeLimit", "PT0S")
    _addElement(settings, "MultipleInstancesPolicy", "IgnoreNew")

    # 步骤 5：动作（路径交给 ElementTree 转义）
    actions = _addElement(task, "Actions", attrib={"Context": "Author"})
    execute = _addElement(actions, "Exec")
    _addElement(execute, "Command", str(executablePath))

    return ElementTree.tostring(task, encoding="unicode")


# 取本地标签名（忽略命名空间）
def _localName(tag: str) -> str:
    """把 '{ns}Tag' 变成 'Tag'。"""
    return tag.rsplit("}", 1)[-1]


# 在 XML 树里按本地名找第一个元素的文本
def _findText(root: ElementTree.Element, name: str) -> str:
    """按本地标签名查找文本，找不到返回空串。"""
    for element in root.iter():
        if _localName(element.tag) == name:
            return (element.text or "").strip()
    return ""


# 解析任务 XML 并校验四项关键设置
def parseTaskSettings(xmlText: str) -> tuple[bool, list[str]]:
    """校验计划任务的四项关键设置。

    Args:
        xmlText: `schtasks /Query /XML` 的输出。

    Returns:
        (是否全部正确, 问题列表)。问题文案带「电池」「执行时限」「权限级别」关键词。
    """
    cleaned: str = xmlText.lstrip("\ufeff").strip()
    startIndex: int = cleaned.find("<")
    if startIndex > 0:
        cleaned = cleaned[startIndex:]
    try:
        root = ElementTree.fromstring(cleaned)
    except ElementTree.ParseError as exc:
        return False, [f"任务 XML 解析失败：{exc}"]

    problems: list[str] = []

    def readFlag(tagName: str) -> str:
        return _findText(root, tagName).lower()

    if readFlag("DisallowStartIfOnBatteries") != "false":
        problems.append("电池：DisallowStartIfOnBatteries 不是 false（用电池开机不会启动）")
    if readFlag("StopIfGoingOnBatteries") != "false":
        problems.append("电池：StopIfGoingOnBatteries 不是 false（拔掉电源会被强制结束）")

    timeLimit: str = _findText(root, "ExecutionTimeLimit").upper()
    if timeLimit not in ("PT0S", ""):
        problems.append(f"执行时限：{timeLimit or '未设置'}（应为 PT0S 表示无限）")

    runLevel: str = _findText(root, "RunLevel")
    if runLevel.lower() != "highestavailable":
        problems.append(f"权限级别：{runLevel or '未设置'}（应为 HighestAvailable）")

    return (not problems), problems


class AutoStartManager:
    """管理 LegionRing 的开机自启。

    属性：
        logger         日志器
        executablePath 当前 exe 绝对路径
    """

    def __init__(self, logger: logging.Logger, executablePath: Path) -> None:
        self.logger: logging.Logger = logger
        """日志器"""
        self.executablePath: Path = executablePath.resolve()
        """exe 绝对路径"""

    # 执行 schtasks 命令
    def _runSchtasks(self, arguments: list[str]) -> tuple[int, str]:
        """调用 schtasks 并返回（返回码, 合并输出）。

        Args:
            arguments: 传给 schtasks 的参数列表（不含程序名）。

        Returns:
            (returncode, output)。超时或启动失败返回 (-1, 原因)。
        """
        command: list[str] = ["schtasks", *arguments]
        # 完整命令行进日志：下次排查「为什么失败」时不用再猜参数拼得对不对
        commandText: str = subprocess.list2cmdline(command)
        try:
            completed = subprocess.run(  # noqa: S603 - 参数固定，无 shell 注入风险
                command,
                capture_output=True,
                timeout=SCHTASKS_TIMEOUT_SECONDS,
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            self.logger.error(
                "schtasks 执行超时：命令=%s 超时上限=%ds",
                commandText,
                SCHTASKS_TIMEOUT_SECONDS,
            )
            return -1, "schtasks 执行超时"
        except OSError as exc:
            self.logger.error("schtasks 启动失败：命令=%s 错误=%s", commandText, exc)
            return -1, f"schtasks 启动失败：{exc}"
        encoding: str = locale.getpreferredencoding(False) or "utf-8"
        output: str = (completed.stdout or b"").decode(encoding, errors="replace")
        errorOutput: str = (completed.stderr or b"").decode(encoding, errors="replace")
        merged: str = f"{output}\n{errorOutput}".strip()
        returnCode: int = int(completed.returncode)
        if returnCode != 0:
            # 失败时把「命令行 + 返回码 + stdout + stderr」整条记下来，一条都不少
            self.logger.warning(
                "schtasks 返回非 0：命令=%s 返回码=%d 输出=%s",
                commandText,
                returnCode,
                merged or "(空)",
            )
        return returnCode, merged

    # 查询计划任务是否存在
    def isTaskRegistered(self) -> bool:
        """计划任务存在时返回 True。"""
        returnCode, _ = self._runSchtasks(["/Query", "/TN", TASK_NAME])
        return returnCode == 0

    # 查询注册表 Run 键是否指向当前 exe
    def isRunKeyRegistered(self) -> bool:
        """注册表 Run 键指向当前 exe 时返回 True。"""
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
                value: str = str(winreg.QueryValueEx(key, RUN_VALUE_NAME)[0])
        except FileNotFoundError:
            return False
        except OSError as exc:
            self.logger.debug("读取 Run 键失败：%s", exc)
            return False
        expectedPath: str = str(self.executablePath)
        return expectedPath.lower() in value.lower()

    # 综合判断是否已开启自启
    def isEnabled(self) -> bool:
        """计划任务或注册表任一存在即视为已开启。"""
        return self.isTaskRegistered() or self.isRunKeyRegistered()

    # 创建计划任务
    def _enableViaTask(self) -> AutoStartResult:
        """用 XML 模板创建登录触发的最高权限任务，并回读校验设置。

        命令行 `/SC ONLOGON /RL HIGHEST` 拿不到「电池限制」「执行时限」这些设置，
        默认值在笔记本上会让任务永不启动或在拔电时被杀，所以改用 `/Create /XML`。
        """
        xmlPath: Path | None = None
        try:
            # 步骤 0：在本程序私有数据目录里用 O_EXCL 独占创建随机名文件。
            # 旧实现写共享 temp + 固定名，程序又是以管理员运行的，本地低权限
            # 进程可以预置/替换该 XML（TOCTOU），且任务建完还会残留文件。
            dataDir: Path = resolveDataDir()
            dataDir.mkdir(parents=True, exist_ok=True)
            fd, tempName = tempfile.mkstemp(
                prefix="LegionRingTask-", suffix=".xml", dir=str(dataDir)
            )
            os.close(fd)
            xmlPath = Path(tempName)

            # 步骤 1：生成 XML（UTF-16 带 BOM，Task Scheduler 最稳）
            xmlText: str = buildTaskXml(self.executablePath)
            xmlPath.write_text(xmlText, encoding=TASK_XML_ENCODING)
            self.logger.debug("任务 XML 已写入 %s（%d 字节）", xmlPath, len(xmlText))

            # 步骤 2：用 XML 建任务
            returnCode, output = self._runSchtasks(
                ["/Create", "/XML", str(xmlPath), "/TN", TASK_NAME, "/F"]
            )
            if returnCode != 0:
                return AutoStartResult(
                    isOk=False,
                    message=f"创建计划任务失败（返回码 {returnCode}）：{output or '无输出'}",
                )

            # 步骤 3：回读校验四项设置，四项都对才算成功
            isOk, problems = self.checkTaskSettings()
            if not isOk:
                self.logger.error("计划任务已创建但设置未生效：%s", "；".join(problems))
                return AutoStartResult(
                    isOk=False,
                    message="计划任务设置未生效：" + "；".join(problems),
                    problems=problems,
                )

            self.logger.info(
                "已创建计划任务 %s -> %s（电池限制已关闭、无执行时限、最高权限）",
                TASK_NAME,
                self.executablePath,
            )
            return AutoStartResult(isOk=True, message="已开启开机自启（计划任务）")
        except OSError as exc:
            self.logger.error("写入任务 XML 失败：%s", exc)
            return AutoStartResult(isOk=False, message=f"写入任务模板失败：{exc}")
        finally:
            # 步骤 4：无论成败都不留临时文件
            if xmlPath is not None:
                try:
                    xmlPath.unlink(missing_ok=True)
                except OSError as exc:  # noqa: BLE001 - 删不掉不该影响结果
                    self.logger.debug("删除临时 XML 失败：%s", exc)

    # 回读校验计划任务的四项关键设置
    def checkTaskSettings(self) -> tuple[bool, list[str]]:
        """查询计划任务并校验电池两项 / 执行时限 / 权限级别。

        Returns:
            (是否全部正确, 问题列表)。任务不存在或查询失败时返回 (False, [原因])。
        """
        returnCode, output = self._runSchtasks(["/Query", "/TN", TASK_NAME, "/XML"])
        if returnCode != 0:
            return False, [f"查询计划任务失败（返回码 {returnCode}）：{output[:200] or '无输出'}"]
        return parseTaskSettings(output)

    # 自愈：任务存在但设置不对时用新 XML 重建（设置已正确则什么都不做）
    def repairTaskSettings(self) -> AutoStartResult:
        """幂等自愈：只在设置不符合要求时重建计划任务。

        Returns:
            AutoStartResult；设置本来正确时返回 isOk=True 且不产生任何写操作。
        """
        isOk, problems = self.checkTaskSettings()
        if isOk:
            self.logger.debug("计划任务设置已正确，无需修复")
            return AutoStartResult(isOk=True, message="计划任务设置已正确")
        if not self.isTaskRegistered():
            self.logger.debug("计划任务不存在，无需修复（等用户自己开启）")
            return AutoStartResult(isOk=True, message="计划任务不存在")

        self.logger.info("计划任务设置需要修复：%s", "；".join(problems))
        result: AutoStartResult = self._enableViaTask()
        if result.isOk:
            self.logger.info("已修复计划任务设置：电池限制/执行时限/权限级别")
        else:
            self.logger.warning("修复计划任务设置失败：%s", result.message)
        return result

    # 写注册表 Run 键作为降级方案
    def _enableViaRunKey(self) -> AutoStartResult:
        """写 HKCU 的 Run 键。"""
        try:
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(
                    key,
                    RUN_VALUE_NAME,
                    0,
                    winreg.REG_SZ,
                    f'"{self.executablePath}"',
                )
        except OSError as exc:
            self.logger.error("写注册表 Run 键失败：%s", exc)
            return AutoStartResult(isOk=False, message=f"写注册表自启失败：{exc}")
        self.logger.info("已降级写入注册表 Run 键：%s", self.executablePath)
        return AutoStartResult(
            isOk=True,
            message="已开启开机自启（注册表降级）",
            isFallback=True,
        )

    # 开启自启（计划任务优先，失败降级注册表）
    def enable(self) -> AutoStartResult:
        """开启开机自启。

        Returns:
            AutoStartResult；计划任务失败会自动尝试注册表降级。
            成功文案区分「计划任务」与「注册表降级」，失败文案同时带两条路径的原因。
        """
        taskResult: AutoStartResult = self._enableViaTask()
        if taskResult.isOk:
            return taskResult
        self.logger.warning("计划任务路径失败，尝试注册表降级：%s", taskResult.message)
        fallbackResult: AutoStartResult = self._enableViaRunKey()
        if fallbackResult.isOk:
            return fallbackResult
        return AutoStartResult(
            isOk=False,
            message=f"{taskResult.message}；注册表降级也失败：{fallbackResult.message}",
        )

    # 关闭自启：删任务 + 清注册表值
    def disable(self) -> AutoStartResult:
        """关闭开机自启，两条路径都清理一遍。

        Returns:
            AutoStartResult。删除计划任务失败视为失败（isOk=False），
            而不是像旧实现那样「部分成功也报成功」。
        """
        isTaskPresent: bool = self.isTaskRegistered()
        isRunKeyPresent: bool = self.isRunKeyRegistered()

        # 步骤 1：本来就是关闭状态且确实没有任何自启项 → 明确告知"无需操作"
        if not isTaskPresent and not isRunKeyPresent:
            self.logger.info("开机自启本来就是关闭状态（计划任务与 Run 键都不存在）")
            return AutoStartResult(isOk=True, message="开机自启本来就是关闭状态")

        hasFailure: bool = False
        messages: list[str] = []

        # 步骤 2：删除计划任务
        if isTaskPresent:
            returnCode, output = self._runSchtasks(["/Delete", "/TN", TASK_NAME, "/F"])
            if returnCode == 0:
                messages.append("已删除计划任务")
            else:
                hasFailure = True
                messages.append(f"删除计划任务失败（返回码 {returnCode}）：{output or '无输出'}")

        # 步骤 3：清理注册表 Run 值（即使删任务失败也继续清，尽量清理干净）
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, RUN_VALUE_NAME)
                messages.append("已清理注册表自启项")
        except FileNotFoundError:
            pass
        except OSError as exc:
            hasFailure = True
            messages.append(f"清理注册表失败：{exc}")
            self.logger.error("清理注册表 Run 值失败：%s", exc)

        # 步骤 4：任何一步失败都返回失败，让上层能提示用户「没真正关掉」
        if hasFailure:
            return AutoStartResult(isOk=False, message="；".join(messages))
        return AutoStartResult(isOk=True, message="已关闭开机自启")
