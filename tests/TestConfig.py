"""配置读写的单元测试：默认值重建、损坏恢复、持久化与映射反查。"""

import json
import logging
import tempfile
import unittest
from pathlib import Path

from core.Config import (
    DEFAULT_ICON_SIZE,
    RingConfig,
    normalizeIconSize,
    normalizePollInterval,
    normalizeValueMap,
)
from core.ModeModel import DEFAULT_CYCLE_ORDER, DEFAULT_MODE_VALUE_MAP, RingMode


def buildTestLogger() -> logging.Logger:
    """构造一个不输出任何内容的测试日志器。"""
    logger: logging.Logger = logging.getLogger("LegionRingTest")
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


class TestConfig(unittest.TestCase):
    """配置文件的加载、校验与落盘。"""

    def setUp(self) -> None:
        self.tempDir = tempfile.TemporaryDirectory()
        self.configPath: Path = Path(self.tempDir.name) / "config.json"
        self.logger: logging.Logger = buildTestLogger()

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def testMissingFileFallsBackToDefaultsAndCreatesFile(self) -> None:
        """配置缺失时用默认值并立即生成文件。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertTrue(self.configPath.exists())
        self.assertEqual(config.iconSize, DEFAULT_ICON_SIZE)
        self.assertEqual(config.cycleOrder, list(DEFAULT_CYCLE_ORDER))
        self.assertEqual(config.modeValueMap, dict(DEFAULT_MODE_VALUE_MAP))
        self.assertFalse(config.isCalibrated)

    def testCorruptFileIsRebuiltWithoutRaising(self) -> None:
        """损坏的 JSON 不会导致启动失败，文件会被重建成合法内容。"""
        self.configPath.write_text("{ 这不是合法 json", encoding="utf-8")
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertEqual(config.iconSize, DEFAULT_ICON_SIZE)
        reloaded = json.loads(self.configPath.read_text(encoding="utf-8"))
        self.assertEqual(reloaded["iconSize"], DEFAULT_ICON_SIZE)

    def testNonObjectRootIsRebuilt(self) -> None:
        """根节点是数组时也按损坏处理。"""
        self.configPath.write_text("[1, 2, 3]", encoding="utf-8")
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertEqual(config.iconSize, DEFAULT_ICON_SIZE)

    def testInvalidFieldsAreNormalized(self) -> None:
        """非法尺寸/间隔/顺序会被纠正成合法值并回写。"""
        self.configPath.write_text(
            json.dumps(
                {
                    "iconSize": 999,
                    "cycleOrder": ["quiet", "quiet", "unknown"],
                    "modeValueMap": {"abc": "quiet", "2": "均衡"},
                    "pollIntervalMs": 5,
                    "isCalibrated": "yes",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertEqual(config.iconSize, DEFAULT_ICON_SIZE)
        # 顺序里的非法项被丢弃，缺失的合法档位按默认顺序补全
        self.assertEqual(
            config.cycleOrder,
            [RingMode.QUIET, RingMode.BALANCED, RingMode.PERFORMANCE, RingMode.CUSTOM],
        )
        self.assertEqual(config.modeValueMap, dict(DEFAULT_MODE_VALUE_MAP))
        self.assertEqual(config.pollIntervalMs, 1000)
        self.assertFalse(config.isCalibrated)

    def testSetIconSizePersistsAndReloads(self) -> None:
        """尺寸修改落盘后重新加载仍然是新值。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertTrue(config.setIconSize(40))
        reloadedConfig: RingConfig = RingConfig(self.configPath, self.logger)
        reloadedConfig.load()
        self.assertEqual(reloadedConfig.iconSize, 40)

    def testSetIconSizeRejectsIllegalValue(self) -> None:
        """非 24/32/40 的尺寸回退默认值。"""
        self.assertEqual(normalizeIconSize(99), DEFAULT_ICON_SIZE)
        self.assertEqual(normalizeIconSize("40"), 40)
        self.assertEqual(normalizeIconSize(None), DEFAULT_ICON_SIZE)

    def testNormalizePollIntervalBounds(self) -> None:
        """轮询间隔越界回退默认值。"""
        self.assertEqual(normalizePollInterval(5), 1000)
        self.assertEqual(normalizePollInterval(9000), 1000)
        self.assertEqual(normalizePollInterval(1500), 1500)

    def testNormalizeValueMapDropsIllegalEntries(self) -> None:
        """映射表只保留「数字键 -> 合法模式名」的项。"""
        self.assertEqual(normalizeValueMap({"1": "quiet", "x": "quiet"}), {"1": "quiet"})
        self.assertEqual(normalizeValueMap({"1": "turbo"}), dict(DEFAULT_MODE_VALUE_MAP))

    def testValueForModeCustomUsesWritable224(self) -> None:
        """默认映射下自定义反查得到 224（实测可写），而不是死值 4。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertEqual(config.valueForMode(RingMode.CUSTOM), 224)
        self.assertEqual(config.valueForMode(RingMode.QUIET), 1)

    def testApplyCalibrationPersistsBothDirections(self) -> None:
        """校准结果会同时写进值映射与写入映射，并标记已校准。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        valueMap: dict[str, str] = {
            "1": RingMode.QUIET.value,
            "2": RingMode.BALANCED.value,
            "3": RingMode.PERFORMANCE.value,
            "255": RingMode.CUSTOM.value,
        }
        setValueMap: dict[str, int] = {
            RingMode.QUIET.value: 1,
            RingMode.BALANCED.value: 2,
            RingMode.PERFORMANCE.value: 3,
            RingMode.CUSTOM.value: 224,
        }
        self.assertTrue(config.applyCalibration(valueMap, setValueMap))

        reloadedConfig: RingConfig = RingConfig(self.configPath, self.logger)
        reloadedConfig.load()
        self.assertTrue(reloadedConfig.isCalibrated)
        self.assertEqual(reloadedConfig.resolveMode(255), (RingMode.CUSTOM, True))
        # 自定义写入值只认实测可写的 224；旧用例里的 4 是死值，会被白名单挡掉
        self.assertEqual(reloadedConfig.valueForMode(RingMode.CUSTOM), 224)

    def testResolveModeReportsUnknownValue(self) -> None:
        """未知原始值会被标记为未知。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        mode, isKnown = config.resolveMode(77)
        self.assertIs(mode, RingMode.CUSTOM)
        self.assertFalse(isKnown)

    def testNextModeUsesLoadedCycleOrder(self) -> None:
        """双击循环遵循配置里的顺序，自定义也参与循环。"""
        self.configPath.write_text(
            json.dumps({"cycleOrder": ["performance", "quiet", "balanced", "custom"]}),
            encoding="utf-8",
        )
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertEqual(
            config.cycleOrder,
            [RingMode.PERFORMANCE, RingMode.QUIET, RingMode.BALANCED, RingMode.CUSTOM],
            "配置里的四档顺序应被完整保留",
        )
        self.assertIs(config.nextMode(RingMode.PERFORMANCE), RingMode.QUIET)
        # 自定义在循环末位，下一档回到循环首位
        self.assertIs(config.nextMode(RingMode.CUSTOM), RingMode.PERFORMANCE)
        self.assertIs(config.nextMode(RingMode.BALANCED), RingMode.CUSTOM)

    def testLegacyCustomInCycleOrderIsKeptAndRewritten(self) -> None:
        """老配置 cycleOrder 含 custom：加载不报错、四档完整保留。"""
        legacyPayload: dict[str, object] = {
            "iconSize": 32,
            "cycleOrder": ["quiet", "balanced", "performance", "custom"],
            "modeValueMap": {
                "1": "quiet",
                "2": "balanced",
                "3": "performance",
                "4": "custom",
                "255": "custom",
            },
            "isCalibrated": False,
        }
        self.configPath.write_text(json.dumps(legacyPayload), encoding="utf-8")

        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()

        self.assertEqual(
            config.cycleOrder,
            [RingMode.QUIET, RingMode.BALANCED, RingMode.PERFORMANCE, RingMode.CUSTOM],
        )
        # 4 / 255 / 224 都解析成自定义
        self.assertEqual(config.resolveMode(4), (RingMode.CUSTOM, True))
        self.assertEqual(config.resolveMode(255), (RingMode.CUSTOM, True))
        self.assertEqual(config.resolveMode(224), (RingMode.CUSTOM, True))

    def testLegacyThreeModeOrderGetsCustomAppended(self) -> None:
        """1.0.3 及以前的老配置只有三档，升级后应自动补上 custom 并回写。"""
        legacyPayload: dict[str, object] = {
            "iconSize": 32,
            "cycleOrder": ["quiet", "balanced", "performance"],
            "isCalibrated": True,
        }
        self.configPath.write_text(json.dumps(legacyPayload), encoding="utf-8")

        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()

        self.assertEqual(
            config.cycleOrder,
            [RingMode.QUIET, RingMode.BALANCED, RingMode.PERFORMANCE, RingMode.CUSTOM],
            "老配置升级后应补入自定义档位",
        )
        rewritten = json.loads(self.configPath.read_text(encoding="utf-8"))
        self.assertIn("custom", rewritten["cycleOrder"], "配置文件没有被回写")

    def testFreshConfigHasFourModeCycleOrder(self) -> None:
        """全新配置的 cycleOrder 包含四档。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertEqual(
            config.cycleOrder,
            [RingMode.QUIET, RingMode.BALANCED, RingMode.PERFORMANCE, RingMode.CUSTOM],
        )
        stored = json.loads(self.configPath.read_text(encoding="utf-8"))
        self.assertIn("custom", stored["cycleOrder"])


if __name__ == "__main__":
    unittest.main()
