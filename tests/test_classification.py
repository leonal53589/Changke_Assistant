"""Independent 0/1 checks with synthetic labels, without training or network calls."""
import csv
from decimal import Decimal
import io
import json
import unittest

import homework_classification as binary
import homework_verify as verify


HEADER = ["y_true", "y_pred"]
ROWS = [["1", "1"], ["1", "1"], ["0", "1"], ["1", "0"], ["1", "0"], ["0", "0"]]
TASK = "Python 二分类实验，正类为 1，请计算准确率、精确率、召回率、F1-score，并撰写报告。"
EXPECTED = {"accuracy": Decimal(1) / 2, "precision": Decimal(2) / 3, "recall": Decimal(1) / 2,
            "f1": Decimal(4) / 7}


class BinaryClassification(unittest.TestCase):
    def test_metric_subset_header_order_and_aliases(self):
        rule = binary.infer(TASK, HEADER, ROWS)
        self.assertEqual(rule["metrics"], list(EXPECTED))
        self.assertEqual(binary.evaluate(rule, ROWS), EXPECTED)
        reversed_rows = [r[::-1] for r in ROWS]
        rule = binary.infer("编程实现查准率、查全率，1 表示正例", ["预测标签", "真实标签"], reversed_rows)
        self.assertEqual((rule["column"], rule["prediction"]), ("真实标签", "预测标签"))
        self.assertEqual(binary.evaluate(rule, reversed_rows), {k: EXPECTED[k] for k in ["precision", "recall"]})
        for positive in ("pos_label=1", "positive class is 1", "1 as the positive class", "将 1 视为正类",
                         "以“1”为正样本", "正类标签：１", "正例取1", "正类 1"):
            rule = binary.infer("Python: compute accuracy, precision, recall, F1. " + positive, HEADER, ROWS)
            self.assertEqual(binary.evaluate(rule, ROWS), EXPECTED, positive)
        rule = binary.infer("计算 accuracy，无需提交报告", ["Y_TRUE", "Y_PRED"], ROWS)
        self.assertEqual(binary.evaluate(rule, ROWS), {"accuracy": Decimal("0.5")})

    def test_ambiguous_tasks_never_guess_a_positive_label_or_averaging(self):
        for statement in ("二分类计算准确率和召回率", "计算精确率，正类为0", "计算F1，正类为 1 或 0",
                          "标签 1 作为正类，0 也作为正类，计算F1", "正类为1，请勿计算召回率，只解释概念",
                          "求查全率，正类 1.5", "二分类实验，无需计算 accuracy", "计算机专业，准确率供参考",
                          "统计样本数量。题目附注中有准确率", "精度说明：precision only", "计算 accuracy_score_v2"):
            self.assertIsNone(binary.infer(statement, HEADER, ROWS), statement)
        for term in ("微平均", "宏平均", "加权", "多分类", "多标签", "训练", "平衡准确率", "按类别",
                     "阈值", "fitting", "multi-class", "weighted", "macro", "micro", "train", "per-class"):
            self.assertIsNone(binary.infer(term + " " + TASK, HEADER, ROWS), term)

    def test_bad_or_undefined_data_are_rejected_without_echoing_values(self):
        rule = binary.infer(TASK, HEADER, ROWS)
        for header in (["truth", "pred"], ["y_true", "y_true"], ["真实标签", "y_pred"], HEADER + ["id"]):
            self.assertIsNone(binary.infer(TASK, header, ROWS))
        for rows in ([], [["-1", "1"]], [["01", "1"]], [["1.0", "0"]], [["1"]], [["0", "1", "2"]],
                     [["1", "private@example.com"]], [["1", ""]], [["0", "0"]], [["1", "0"]], [["0", "1"]]):
            self.assertIsNone(binary.infer(TASK, HEADER, rows))
            with self.assertRaises(ValueError) as exc:
                binary.evaluate(rule, rows)
            self.assertNotIn("private", str(exc.exception))
        zeros = [["0", "0"]]
        self.assertEqual(binary.evaluate(binary.infer("计算准确率", HEADER, zeros), zeros),
                         {"accuracy": Decimal(1)})
        misses = [["1", "0"], ["0", "1"]]
        self.assertEqual(binary.evaluate(rule, misses), dict.fromkeys(EXPECTED, Decimal(0)))

    def test_variant_metrics_change_and_swapped_columns_are_detected(self):
        for header in (HEADER, HEADER[::-1]):
            rule = binary.infer(TASK, header, ROWS)
            for n in range(5, 21):
                variants = [binary.variants(rule, ROWS, ix, n) for ix in (0, 1)]
                a, b = (binary.evaluate(rule, v) for v in variants)
                self.assertEqual(a["precision"], Decimal(n) / (n + 2))
                self.assertEqual(b["recall"], Decimal(2) / n)
                self.assertTrue(all(a[k] != b[k] for k in EXPECTED))
                for vals in (a, b):
                    self.assertNotEqual(vals["precision"], vals["recall"])
                for sample in variants:
                    self.assertTrue(all(set(pair) <= {"0", "1"} for pair in sample))

    def test_table_to_independent_runs_and_report(self):
        for name, sep, header in (("r.csv", ",", HEADER), ("标签.tsv", "\t", ["真实标签", "预测标签"])):
            raw = ("\n".join(sep.join(row) for row in [header, *ROWS]) + "\n").encode()
            inputs = {name: raw}
            rule = verify.infer({"title": TASK}, inputs)
            self.assertTrue(rule["classification"])
            self.assertIn(name, verify.instruction(rule))
            self.assertIn("CHANGKE_METRICS", verify.instruction(rule))

            def execute(data):
                rows = list(csv.reader(io.StringIO(data[name].decode()), delimiter=sep))[1:]
                hits = rows.count(["1", "1"])
                predicted = sum(int(y) for x, y in rows)
                actual = sum(int(x) for x, y in rows)
                scores = dict(accuracy=sum(x == y for x, y in rows) / len(rows),
                              precision=hits / predicted, recall=hits / actual, f1=2 * hits / (actual + predicted))
                return dict(ok=True, exit_code=0, stdout="CHANGKE_METRICS " + json.dumps(scores))

            original = execute(inputs)
            trials = verify.assess(rule, inputs, original, execute, lambda: None)
            self.assertEqual([row["passed"] for row in trials], [True, True, True])
            fixed = verify.assess(rule, inputs, original, lambda _: original, lambda: None)
            self.assertEqual([row["passed"] for row in fixed], [True, False, False])
            report = [{"name": "分类.docx", "content": "准确率=0.50，查准率=66.67%，查全率=50%，F1值=0.5714"}]
            self.assertFalse(verify.review(report, original["stdout"], {}, required=rule["metrics"]))
            report[0]["content"] += "。precision=50%"
            self.assertTrue(verify.review(report, original["stdout"], {}, required=rule["metrics"]))
