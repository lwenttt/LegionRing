"""模式模型的单元测试：值解析、循环推进、顺序规范化、校准映射构建。"""

import unittest

from core.ModeModel import (
    CALIBRATION_SET_VALUES,
    COLOR_UNAVAILABLE,
    CUSTOM_SET_VALUE,
    DEFAULT_CYCLE_ORDER,
    DEFAULT_MODE_VALUE_MAP,
    SWITCHABLE_MODES,
    RingMode,
    buildCalibrationMaps,
    colorForMode,
    isSwitchable,
    labelForMode,
    modeFromRegisterValue,
    nextMode,
    normalizeCycleOrder,
    normalizeSwitchableOrder,
    parseModeName,
)


class TestModeModel(unittest.TestCase):
    """纯逻辑模式的解析与推进。"""

    def testParseModeNameIsCaseInsensitiveAndTrimmed(self) -> None:
        """模式名解析忽略大小写与空白，非法输入返回 None。"""
        self.assertIs(parseModeName(" Balanced "), RingMode.BALANCED)
        self.assertIsNone(parseModeName("turbo"))
        self.assertIsNone(parseModeName(3))

    def testKnownRegisterValuesMapToModes(self) -> None:
        """默认映射下 1/2/3/4/255 全部可识别。"""
        self.assertEqual(modeFromRegisterValue(1, DEFAULT_MODE_VALUE_MAP), (RingMode.QUIET, True))
        self.assertEqual(
            modeFromRegisterValue(2, DEFAULT_MODE_VALUE_MAP), (RingMode.BALANCED, True)
        )
        self.assertEqual(
            modeFromRegisterValue(3, DEFAULT_MODE_VALUE_MAP), (RingMode.PERFORMANCE, True)
        )
        self.assertEqual(
            modeFromRegisterValue(255, DEFAULT_MODE_VALUE_MAP), (RingMode.CUSTOM, True)
        )

    def testUnknownRegisterValueFallsBackToCustomWithFlag(self) -> None:
        """未知原始值按自定义显示，同时标记为未知以便记日志。"""
        mode, isKnown = modeFromRegisterValue(9, DEFAULT_MODE_VALUE_MAP)
        self.assertIs(mode, RingMode.CUSTOM)
        self.assertFalse(isKnown)

    def testNextModeCyclesThroughFourModes(self) -> None:
        """双击四档循环：安静→均衡→野兽→自定义→安静。"""
        self.assertIs(nextMode(RingMode.QUIET, DEFAULT_CYCLE_ORDER), RingMode.BALANCED)
        self.assertIs(nextMode(RingMode.BALANCED, DEFAULT_CYCLE_ORDER), RingMode.PERFORMANCE)
        self.assertIs(nextMode(RingMode.PERFORMANCE, DEFAULT_CYCLE_ORDER), RingMode.CUSTOM)
        self.assertIs(nextMode(RingMode.CUSTOM, DEFAULT_CYCLE_ORDER), RingMode.QUIET)

    def testEightConsecutiveStepsStayInFourModes(self) -> None:
        """连续双击 8 次：均衡→野兽→自定义→安静→…，四档完整循环两圈。"""
        expected: list[RingMode] = [
            RingMode.BALANCED,
            RingMode.PERFORMANCE,
            RingMode.CUSTOM,
            RingMode.QUIET,
            RingMode.BALANCED,
            RingMode.PERFORMANCE,
            RingMode.CUSTOM,
            RingMode.QUIET,
        ]
        current: RingMode = RingMode.QUIET
        for index, expectedMode in enumerate(expected):
            current = nextMode(current, DEFAULT_CYCLE_ORDER)
            self.assertIs(current, expectedMode, f"第 {index + 1} 次双击结果不对")
            self.assertIn(current, SWITCHABLE_MODES)

    def testNextModeFromCustomContinuesToQuiet(self) -> None:
        """当前是自定义时，双击回到循环首位（安静）；空顺序回落默认首位。"""
        self.assertIs(nextMode(RingMode.CUSTOM, DEFAULT_CYCLE_ORDER), RingMode.QUIET)
        self.assertIs(nextMode(RingMode.CUSTOM, []), RingMode.QUIET)
        # 顺序里只剩自定义时，自定义就是唯一合法项，下一档仍是它自己
        self.assertIs(nextMode(RingMode.CUSTOM, [RingMode.CUSTOM]), RingMode.CUSTOM)

    def testSwitchableModesIncludesCustom(self) -> None:
        """四档全部可切换，自定义已纳入（224 真机实测可写）。"""
        self.assertEqual(
            SWITCHABLE_MODES,
            (RingMode.QUIET, RingMode.BALANCED, RingMode.PERFORMANCE, RingMode.CUSTOM),
        )
        self.assertIn(RingMode.CUSTOM, SWITCHABLE_MODES)
        self.assertEqual(list(DEFAULT_CYCLE_ORDER), list(SWITCHABLE_MODES))
        self.assertTrue(isSwitchable(RingMode.PERFORMANCE))
        self.assertTrue(isSwitchable(RingMode.CUSTOM))
        self.assertFalse(isSwitchable(None))

    def testNextModeFromUnknownStartsAtFirst(self) -> None:
        """当前模式未知时从顺序首位开始。"""
        self.assertIs(nextMode(None, DEFAULT_CYCLE_ORDER), RingMode.QUIET)
        self.assertIs(nextMode(None, []), RingMode.QUIET)

    def testNextModeHonoursCustomOrder(self) -> None:
        """自定义顺序生效，不按枚举顺序。"""
        customOrder = [RingMode.PERFORMANCE, RingMode.QUIET]
        self.assertIs(nextMode(RingMode.PERFORMANCE, customOrder), RingMode.QUIET)
        self.assertIs(nextMode(RingMode.QUIET, customOrder), RingMode.PERFORMANCE)

    def testNormalizeCycleOrderDropsInvalidAndDuplicates(self) -> None:
        """顺序规范化会去重并丢弃非法项。"""
        self.assertEqual(
            normalizeCycleOrder(["balanced", "quiet", "balanced", "turbo"]),
            [RingMode.BALANCED, RingMode.QUIET],
        )
        self.assertEqual(normalizeCycleOrder("broken"), list(DEFAULT_CYCLE_ORDER))
        self.assertEqual(normalizeCycleOrder([]), list(DEFAULT_CYCLE_ORDER))

    def testNormalizeSwitchableOrderKeepsCustom(self) -> None:
        """可切换顺序规范化保留 custom（已可切换）；全部非法时回落到默认四档。"""
        self.assertEqual(
            normalizeSwitchableOrder(["quiet", "balanced", "performance", "custom"]),
            [RingMode.QUIET, RingMode.BALANCED, RingMode.PERFORMANCE, RingMode.CUSTOM],
        )
        self.assertEqual(normalizeSwitchableOrder(["custom"]), [RingMode.CUSTOM])
        self.assertEqual(normalizeSwitchableOrder("broken"), list(SWITCHABLE_MODES))

    def testColorsAndLabels(self) -> None:
        """配色与中文标签符合规格；不可用为灰色。"""
        self.assertEqual(colorForMode(RingMode.PERFORMANCE), "#EF4444")
        self.assertEqual(colorForMode(None), COLOR_UNAVAILABLE)
        self.assertEqual(labelForMode(RingMode.PERFORMANCE), "野兽模式")
        self.assertEqual(labelForMode(RingMode.CUSTOM), "自定模式")
        self.assertEqual(labelForMode(None), "未知")

    def testBuildCalibrationMapsCoversAllFourModes(self) -> None:
        """校准覆盖四档，自定义映射到 224 并记入写入表。"""
        valueMap, setValueMap, mismatches, isComplete = buildCalibrationMaps(
            {1: 1, 2: 2, 3: 3, 224: 224},
            DEFAULT_MODE_VALUE_MAP,
            {},
        )
        self.assertEqual(setValueMap[RingMode.QUIET.value], 1)
        self.assertEqual(setValueMap[RingMode.BALANCED.value], 2)
        self.assertEqual(setValueMap[RingMode.PERFORMANCE.value], 3)
        self.assertEqual(setValueMap[RingMode.CUSTOM.value], 224)
        self.assertEqual(mismatches, [])
        self.assertTrue(isComplete)

    def testBuildCalibrationMapsKeepsCustomDisplayFallback(self) -> None:
        """4/255→自定义 的显示兜底必须保留（不同机型读到的别名不同）。"""
        valueMap, _, _, _ = buildCalibrationMaps({1: 1, 2: 2, 3: 3}, DEFAULT_MODE_VALUE_MAP, {})
        self.assertEqual(valueMap["4"], RingMode.CUSTOM.value)
        self.assertEqual(valueMap["255"], RingMode.CUSTOM.value)
        self.assertEqual(valueMap["224"], RingMode.CUSTOM.value)

    def testCalibrationSetValuesIncludeCustom224(self) -> None:
        """校准序列是 1/2/3/224，绝不包含死值 4。"""
        self.assertEqual(CALIBRATION_SET_VALUES, [1, 2, 3, 224])
        self.assertNotIn(4, CALIBRATION_SET_VALUES)
        self.assertEqual(CUSTOM_SET_VALUE, 224)

    def testBuildCalibrationMapsHandlesPartialFailure(self) -> None:
        """有档位读回失败时不算完整校准，并在差异列表里标注。"""
        valueMap, setValueMap, mismatches, isComplete = buildCalibrationMaps(
            {1: 1},
            DEFAULT_MODE_VALUE_MAP,
            {},
        )
        self.assertEqual(valueMap["1"], RingMode.QUIET.value)
        self.assertEqual(setValueMap[RingMode.QUIET.value], 1)
        self.assertIn("2->读取失败", mismatches)
        self.assertFalse(isComplete)


if __name__ == "__main__":
    unittest.main()
