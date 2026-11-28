"""WMI 封装的单元测试：用假 COM 对象验证读取、写入与异常分类。

注意：全部使用 mock 会话，绝不碰真实设备，避免改变用户风扇模式。
"""

import logging
import unittest

from core.WmiControl import (
    WmiClient,
    WmiErrorKind,
    extractIntData,
)


def buildTestLogger() -> logging.Logger:
    """构造一个不输出内容的测试日志器。"""
    logger: logging.Logger = logging.getLogger("LegionRingWmiTest")
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


class FakeComError(Exception):
    """模拟 pywin32 的 com_error：args[0] 是 HRESULT。"""


class FakeInstance:
    """模拟 LENOVO_GAMEZONE_DATA 的一个实例。"""

    def __init__(
        self,
        modeValue: int = 2,
        readError: BaseException | None = None,
        writeError: BaseException | None = None,
        wrapInTuple: bool = False,
    ) -> None:
        self.modeValue: int = modeValue
        self.readError: BaseException | None = readError
        self.writeError: BaseException | None = writeError
        self.wrapInTuple: bool = wrapInTuple
        self.writtenValues: list[int] = []

    def GetSmartFanMode(self):  # noqa: N802 - 模拟 COM 方法名
        """返回当前模式值，或抛出预设异常。"""
        if self.readError is not None:
            raise self.readError
        if self.wrapInTuple:
            return (self.modeValue,)
        return self.modeValue

    def SetSmartFanMode(self, value: int) -> None:  # noqa: N802 - 模拟 COM 方法名
        """记录写入值，或抛出预设异常。"""
        if self.writeError is not None:
            raise self.writeError
        self.writtenValues.append(int(value))

    def GetThermalMode(self):  # noqa: N802 - 模拟 COM 方法名
        """返回固定热模式值。"""
        return 2

    def GetVersion(self):  # noqa: N802 - 模拟 COM 方法名
        """返回固定接口版本。"""
        return 17


class FakeSession:
    """模拟 winmgmts:root/WMI 服务对象。"""

    def __init__(self, instance: FakeInstance) -> None:
        self.instance: FakeInstance = instance

    def ExecQuery(self, query: str):  # noqa: N802 - 模拟 COM 方法名
        """返回唯一实例。"""
        del query
        return [self.instance]


class TestWmiControl(unittest.TestCase):
    """WmiClient 的行为验证。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildTestLogger()

    def buildClient(self, instance: FakeInstance) -> WmiClient:
        """用假会话构造客户端。"""
        session: FakeSession = FakeSession(instance)
        return WmiClient(self.logger, sessionFactory=lambda: session)

    def testReadSmartFanModeReturnsValue(self) -> None:
        """正常读取返回原始值与 OK 分类。"""
        client: WmiClient = self.buildClient(FakeInstance(modeValue=3))
        result = client.readSmartFanMode()
        self.assertTrue(result.isOk)
        self.assertEqual(result.value, 3)
        self.assertIs(result.errorKind, WmiErrorKind.OK)

    def testReadToleratesTupleReturnValue(self) -> None:
        """pywin32 返回单元素元组时也能解析。"""
        client: WmiClient = self.buildClient(FakeInstance(modeValue=4, wrapInTuple=True))
        result = client.readSmartFanMode()
        self.assertTrue(result.isOk)
        self.assertEqual(result.value, 4)

    def testAccessDeniedIsClassified(self) -> None:
        """E_ACCESSDENIED 被归类为 DENIED，供 UI 显示灰环与权限提示。"""
        denied = FakeComError(-2147024891, "Access is denied")
        client: WmiClient = self.buildClient(FakeInstance(readError=denied))
        result = client.readSmartFanMode()
        self.assertFalse(result.isOk)
        self.assertIs(result.errorKind, WmiErrorKind.DENIED)

    def testGenericErrorIsClassified(self) -> None:
        """其它异常归类为 ERROR。"""
        client: WmiClient = self.buildClient(FakeInstance(readError=RuntimeError("boom")))
        result = client.readSmartFanMode()
        self.assertFalse(result.isOk)
        self.assertIs(result.errorKind, WmiErrorKind.ERROR)

    def testDeniedDuringInstanceLookupIsClassified(self) -> None:
        """枚举实例阶段被拒绝访问时，仍要归类为 DENIED（真实环境即此路径）。"""

        class DeniedSession:
            def ExecQuery(self, query: str):
                del query
                raise FakeComError(-2147217405, "OLE error 0x80041003")

            def __getattr__(self, name: str):
                raise AttributeError(name)

        client: WmiClient = WmiClient(self.logger, sessionFactory=lambda: DeniedSession())
        result = client.readSmartFanMode()
        self.assertFalse(result.isOk)
        self.assertIs(result.errorKind, WmiErrorKind.DENIED)

    def testWriteRecordsValue(self) -> None:
        """写入成功时把值透传给 COM 方法。"""
        instance: FakeInstance = FakeInstance()
        client: WmiClient = self.buildClient(instance)
        result = client.writeSmartFanMode(3)
        self.assertTrue(result.isOk)
        self.assertEqual(instance.writtenValues, [3])

    def testWriteFailureIsReported(self) -> None:
        """写入失败返回 isOk=False 且归类正确。"""
        denied = FakeComError(-2147024893, "denied")
        instance: FakeInstance = FakeInstance(writeError=denied)
        client: WmiClient = self.buildClient(instance)
        result = client.writeSmartFanMode(1)
        self.assertFalse(result.isOk)
        self.assertEqual(instance.writtenValues, [])

    def testReadThermalModeAndVersion(self) -> None:
        """辅助读取接口可用。"""
        client: WmiClient = self.buildClient(FakeInstance())
        self.assertEqual(client.readThermalMode().value, 2)
        self.assertEqual(client.readVersion().value, 17)

    def testMissingInstanceIsReportedAsError(self) -> None:
        """会话完全不可用时返回错误而不是抛异常。"""

        class EmptySession:
            def ExecQuery(self, query: str):
                del query
                return []

            def __getattr__(self, name: str):
                raise AttributeError(name)

        client: WmiClient = WmiClient(self.logger, sessionFactory=lambda: EmptySession())
        result = client.readSmartFanMode()
        self.assertFalse(result.isOk)
        self.assertIs(result.errorKind, WmiErrorKind.ERROR)


class TestExtractIntData(unittest.TestCase):
    """返回值解析工具的边界情况。"""

    def testPlainInt(self) -> None:
        self.assertEqual(extractIntData(7), 7)

    def testSingleElementTuple(self) -> None:
        self.assertEqual(extractIntData((5,)), 5)

    def testObjectWithDataAttribute(self) -> None:
        class Holder:
            Data = 9

        self.assertEqual(extractIntData(Holder()), 9)

    def testNoneAndUnparsable(self) -> None:
        self.assertIsNone(extractIntData(None))
        self.assertIsNone(extractIntData("abc"))

    def testBooleanIsConverted(self) -> None:
        self.assertEqual(extractIntData(True), 1)


if __name__ == "__main__":
    unittest.main()
