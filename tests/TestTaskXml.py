"""计划任务 XML 模板与设置自愈（第九轮）的单元测试。

背景（用户机器实测的任务配置）：
    DisallowStartIfOnBatteries : True     ← 用电池开机根本不启动
    StopIfGoingOnBatteries     : True     ← 运行中拔电，任务计划程序直接杀进程
    ExecutionTimeLimit         : PT72H    ← 连续跑 72 小时被强制结束
命令行 `schtasks /Create /SC ONLOGON` 没有这些开关，必须改用 `/Create /XML`。

铁律：**绝不真的创建/修改计划任务**，`_runSchtasks` 全部 mock。
"""

import logging
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import core.AutoStart as autoStartModule  # noqa: E402
from core.AutoStart import (  # noqa: E402
    AutoStartManager,
    AutoStartResult,
    buildTaskXml,
    parseTaskSettings,
)

VALID_XML: str = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Author>legion</Author></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>
  <Principals><Principal id="Author">
    <UserId>legion</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>HighestAvailable</RunLevel>
  </Principal></Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
  </Settings>
  <Actions Context="Author"><Exec><Command>D:\\Tools\\LegionRing\\LegionRing.exe</Command></Exec></Actions>
</Task>
"""


# 构造一个不输出内容的日志器
def buildQuietLogger(name: str) -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


# 按标签本地名取文本
def findText(xmlText: str, tagName: str) -> str:
    """从 XML 字符串里取指定标签的文本（忽略命名空间）。"""
    root = ElementTree.fromstring(xmlText)
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == tagName:
            return (element.text or "").strip()
    return ""


class TestTaskXml(unittest.TestCase):
    """XML 模板本身。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingTaskXml")

    def testTaskXmlContainsRequiredSettings(self) -> None:
        """生成的 XML 必须含四项关键设置且值正确。"""
        xmlText: str = buildTaskXml(Path(r"D:\Tools\LegionRing\LegionRing.exe"), "legion")

        self.assertEqual(findText(xmlText, "DisallowStartIfOnBatteries"), "false")
        self.assertEqual(findText(xmlText, "StopIfGoingOnBatteries"), "false")
        self.assertEqual(findText(xmlText, "ExecutionTimeLimit"), "PT0S")
        self.assertEqual(findText(xmlText, "RunLevel"), "HighestAvailable")
        # 触发器与多实例策略也要在
        self.assertEqual(findText(xmlText, "LogonTrigger"), "")
        self.assertEqual(findText(xmlText, "MultipleInstancesPolicy"), "IgnoreNew")
        self.assertEqual(findText(xmlText, "LogonType"), "InteractiveToken")

    def testTaskXmlEscapesExecutablePath(self) -> None:
        """路径含 & 与空格时 XML 仍可解析，Command 原样还原。"""
        trickyPath = Path(r"D:\Tools & Games\Legion Ring\LegionRing & Co.exe")
        xmlText: str = buildTaskXml(trickyPath, "legion")

        self.assertIn("&amp;", xmlText, "路径里的 & 没有被转义")
        root = ElementTree.fromstring(xmlText)  # 解析不抛异常即为合格
        self.assertIsNotNone(root)
        self.assertEqual(findText(xmlText, "Command"), str(trickyPath))

    def testTaskXmlRootUsesDefaultNamespace(self) -> None:
        """根元素用默认命名空间（不能出现 ns0: 前缀，schtasks 解析更稳）。"""
        xmlText: str = buildTaskXml(Path(r"D:\Tools\LegionRing\LegionRing.exe"))
        self.assertNotIn("ns0:", xmlText)
        self.assertIn(autoStartModule.TASK_XML_NAMESPACE, xmlText)


class TestEnableViaTask(unittest.TestCase):
    """用 XML 建任务 + 回读校验。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingTaskEnable")
        self.manager: AutoStartManager = AutoStartManager(
            self.logger, PROJECT_DIR / "dist" / "LegionRing.exe"
        )

    def testEnableVerifiesSettingsAfterCreate(self) -> None:
        """建完回读：设置正确 → isOk=True；设置错误 → isOk=False 且指出是哪项。"""
        with mock.patch.object(
            self.manager, "_runSchtasks", side_effect=[(0, "成功"), (0, VALID_XML)]
        ) as runMock:
            result = self.manager._enableViaTask()
        self.assertTrue(result.isOk, result.message)
        self.assertEqual(result.message, "已开启开机自启（计划任务）")
        createArgs = runMock.call_args_list[0].args[0]
        self.assertIn("/Create", createArgs)
        self.assertIn("/XML", createArgs, "没有走 /Create /XML 路径")
        self.assertIn("/F", createArgs)

    def testEnableFailsWhenBatterySettingNotApplied(self) -> None:
        """回读发现电池限制仍为 true → isOk=False，消息里点名「电池」。"""
        brokenXml: str = VALID_XML.replace(
            "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
            "<DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>",
        )
        with mock.patch.object(
            self.manager, "_runSchtasks", side_effect=[(0, "成功"), (0, brokenXml)]
        ):
            result = self.manager._enableViaTask()

        self.assertFalse(result.isOk)
        self.assertIn("电池", result.message)
        self.assertTrue(result.problems, "问题列表为空")

    def testEnableFailsWhenExecutionLimitNotApplied(self) -> None:
        """回读发现执行时限仍是 PT72H → isOk=False，消息里点名「执行时限」。"""
        brokenXml: str = VALID_XML.replace(
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
            "<ExecutionTimeLimit>PT72H</ExecutionTimeLimit>",
        )
        with mock.patch.object(
            self.manager, "_runSchtasks", side_effect=[(0, "成功"), (0, brokenXml)]
        ):
            result = self.manager._enableViaTask()

        self.assertFalse(result.isOk)
        self.assertIn("执行时限", result.message)

    def testTempXmlFileIsDeleted(self) -> None:
        """无论成功失败，临时 XML 都必须删掉。"""
        tempPath: Path = Path(tempfile.gettempdir()) / autoStartModule.TASK_XML_FILE_NAME

        for sideEffect in ([(0, "成功"), (0, VALID_XML)], [(1, "拒绝访问")], [(-1, "超时")]):
            with self.subTest(sideEffect=sideEffect):
                with mock.patch.object(self.manager, "_runSchtasks", side_effect=sideEffect):
                    self.manager._enableViaTask()
                self.assertFalse(tempPath.exists(), "临时 XML 残留")

    def testTaskXmlUsesPrivateRandomNameAndCleansUp(self) -> None:
        """1.3.1：XML 必须落在私有数据目录、用随机名，且用后即删。

        旧实现写共享 %TEMP% + 固定名 LegionRingTask.xml，程序又以管理员运行，
        本地低权限进程可预置/替换该 XML（TOCTOU），任务建完还会残留文件。
        """
        with tempfile.TemporaryDirectory() as privateDir:
            privatePath: Path = Path(privateDir)
            capturedPaths: list[Path] = []

            def fakeRun(args):
                """捕获 /Create /XML 后面的路径，并确认此刻文件已写好。"""
                for index, item in enumerate(args):
                    if item == "/XML" and index + 1 < len(args):
                        xmlPath = Path(args[index + 1])
                        capturedPaths.append(xmlPath)
                        self.assertTrue(xmlPath.exists(), "schtasks 调用时 XML 应已写好")
                return (0, "成功") if "/Create" in args else (0, VALID_XML)

            with mock.patch.object(
                autoStartModule, "resolveDataDir", return_value=privatePath
            ), mock.patch.object(self.manager, "_runSchtasks", side_effect=fakeRun):
                result = self.manager._enableViaTask()

            self.assertTrue(result.isOk, result.message)
            self.assertEqual(len(capturedPaths), 1)
            xmlPath = capturedPaths[0]
            self.assertEqual(xmlPath.parent, privatePath, "XML 不在私有数据目录")
            self.assertTrue(xmlPath.name.startswith("LegionRingTask-"))
            self.assertTrue(xmlPath.name.endswith(".xml"))
            self.assertNotEqual(xmlPath.name, autoStartModule.TASK_XML_FILE_NAME)
            self.assertFalse(xmlPath.exists(), "临时 XML 用后未删除")
            self.assertEqual(
                list(privatePath.glob("LegionRingTask-*.xml")), [], "私有目录残留随机 XML"
            )


class TestCheckAndRepair(unittest.TestCase):
    """设置校验与幂等自愈。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingTaskRepair")
        self.manager: AutoStartManager = AutoStartManager(
            self.logger, PROJECT_DIR / "dist" / "LegionRing.exe"
        )

    def testCheckTaskSettingsDetectsBatteryFlags(self) -> None:
        """四种错误配置各命中一次，问题文案含关键词。"""
        cases: list[tuple[str, str, str]] = [
            (
                "电池启动限制",
                "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
                "<DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>",
            ),
            (
                "电池拔电杀进程",
                "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
                "<StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>",
            ),
            (
                "执行时限",
                "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
                "<ExecutionTimeLimit>PT72H</ExecutionTimeLimit>",
            ),
            (
                "权限级别",
                "<RunLevel>HighestAvailable</RunLevel>",
                "<RunLevel>LeastPrivilege</RunLevel>",
            ),
        ]
        for name, good, bad in cases:
            with self.subTest(case=name):
                brokenXml: str = VALID_XML.replace(good, bad)
                isOk, problems = parseTaskSettings(brokenXml)
                self.assertFalse(isOk, f"{name} 没有被检出")
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(
                    any(keyword in problems[0] for keyword in ("电池", "执行时限", "权限级别")),
                    problems,
                )

        isOk, problems = parseTaskSettings(VALID_XML)
        self.assertTrue(isOk, problems)
        self.assertEqual(problems, [])

    def testCheckTaskSettingsReadsXmlFromQuery(self) -> None:
        """checkTaskSettings 走 /Query /TN LegionRing /XML 并解析输出。"""
        with mock.patch.object(
            self.manager, "_runSchtasks", return_value=(0, VALID_XML)
        ) as runMock:
            isOk, problems = self.manager.checkTaskSettings()
        self.assertTrue(isOk)
        self.assertEqual(problems, [])
        self.assertEqual(runMock.call_args.args[0], ["/Query", "/TN", "LegionRing", "/XML"])

    def testCheckTaskSettingsHandlesQueryFailure(self) -> None:
        """查询失败（任务不存在）返回 (False, 原因)，不抛异常。"""
        with mock.patch.object(self.manager, "_runSchtasks", return_value=(1, "找不到任务")):
            isOk, problems = self.manager.checkTaskSettings()
        self.assertFalse(isOk)
        self.assertIn("查询计划任务失败", problems[0])

    def testRepairIsIdempotentWhenSettingsCorrect(self) -> None:
        """设置已正确 → 一次 /Create 都不发生。"""
        with mock.patch.object(
            self.manager, "_runSchtasks", return_value=(0, VALID_XML)
        ) as runMock:
            result = self.manager.repairTaskSettings()

        self.assertTrue(result.isOk)
        self.assertEqual(result.message, "计划任务设置已正确")
        createCalls = [
            call for call in runMock.call_args_list if "/Create" in call.args[0]
        ]
        self.assertEqual(createCalls, [], "设置正确却重建了任务（不幂等）")

    def testRepairRebuildsWhenSettingsWrong(self) -> None:
        """设置不对 → 用新 XML 重建，并回读确认修好。"""
        brokenXml: str = VALID_XML.replace(
            "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
            "<DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>",
        ).replace(
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
            "<ExecutionTimeLimit>PT72H</ExecutionTimeLimit>",
        )
        # 调用顺序：Query(坏) → isTaskRegistered(存在) → Create → Query(好)
        with mock.patch.object(
            self.manager,
            "_runSchtasks",
            side_effect=[(0, brokenXml), (0, "exists"), (0, "成功"), (0, VALID_XML)],
        ) as runMock:
            result = self.manager.repairTaskSettings()

        self.assertTrue(result.isOk, result.message)
        calls = [call.args[0] for call in runMock.call_args_list]
        createCalls = [c for c in calls if "/Create" in c]
        self.assertEqual(len(createCalls), 1, f"没有重建任务：{calls}")
        self.assertIn("/XML", createCalls[0])

    def testRepairSkipsWhenTaskAbsent(self) -> None:
        """任务不存在时不做任何写操作（等用户自己开启）。"""
        with mock.patch.object(
            self.manager, "_runSchtasks", return_value=(1, "找不到任务")
        ) as runMock:
            result = self.manager.repairTaskSettings()

        self.assertTrue(result.isOk)
        self.assertIn("不存在", result.message)
        createCalls = [c for c in runMock.call_args_list if "/Create" in c.args[0]]
        self.assertEqual(createCalls, [])

    def testRepairFailureReturnsNotOk(self) -> None:
        """重建失败（Create 返回非 0）时返回 isOk=False，不抛异常。"""
        brokenXml: str = VALID_XML.replace(
            "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
            "<StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>",
        )
        with mock.patch.object(
            self.manager,
            "_runSchtasks",
            side_effect=[(0, brokenXml), (0, "exists"), (1, "拒绝访问")],
        ):
            result = self.manager.repairTaskSettings()
        self.assertFalse(result.isOk)
        self.assertIn("创建计划任务失败", result.message)

    def testRepairRunsOnlyWhenElevated(self) -> None:
        """非管理员时启动流程不做修复尝试。"""
        from PySide6.QtWidgets import QApplication

        import core.LegionRingApp as appModule

        if QApplication.instance() is None:
            QApplication([])
        tempDir = tempfile.TemporaryDirectory()
        self.addCleanup(tempDir.cleanup)
        from core.Config import RingConfig

        config: RingConfig = RingConfig(Path(tempDir.name) / "config.json", self.logger)
        config.load()
        controller = appModule.LegionRingApp(
            self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
        )
        controller.hasPermission = False
        controller.autoStart.repairTaskSettings = mock.MagicMock(
            return_value=AutoStartResult(isOk=True, message="不该被调用")
        )

        with mock.patch.object(appModule.threading, "Thread") as threadMock:
            controller.scheduleAutoStartSelfHeal()

        self.assertFalse(threadMock.called, "非管理员却起了自愈线程")
        self.assertFalse(controller.autoStart.repairTaskSettings.called)
        controller.isQuitting = True

    def testSelfHealFailureOnlyWarns(self) -> None:
        """自愈失败只记一条 WARNING，不抛异常。"""
        from PySide6.QtWidgets import QApplication

        import core.LegionRingApp as appModule

        if QApplication.instance() is None:
            QApplication([])
        tempDir = tempfile.TemporaryDirectory()
        self.addCleanup(tempDir.cleanup)
        from core.Config import RingConfig

        config: RingConfig = RingConfig(Path(tempDir.name) / "config.json", self.logger)
        config.load()
        controller = appModule.LegionRingApp(
            self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
        )
        controller.autoStart.repairTaskSettings = mock.MagicMock(
            side_effect=RuntimeError("schtasks 炸了")
        )
        with self.assertLogs(self.logger, level="WARNING") as captured:
            controller.selfHealTaskSettings()
        self.assertIn("自愈异常", "\n".join(captured.output))
        controller.isQuitting = True


if __name__ == "__main__":
    unittest.main()
