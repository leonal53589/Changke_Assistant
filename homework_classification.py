"""Independent checks for two-column 0/1 label tables, without an ML library."""
from __future__ import annotations

from decimal import Decimal
import re
import unicodedata


LABELS = {
    "accuracy": r"准确率|accuracy",
    "precision": r"精确率|查准率|precision",
    "recall": r"召回率|查全率|recall",
    "f1": r"f1(?:[-_ ]?(?:score|值|得分|分数))?",
}
_HEADERS = (("y_true", "y_pred"), ("真实标签", "预测标签"))
_METRICS = {k: re.compile(r"(?<![a-z0-9_])(?:" + value + r")(?![a-z0-9_])") for k, value in LABELS.items()}
_AMBIGUOUS = re.compile(
    r"[宏微]\s*(?:观|平均|f1|精确率|召回率|查准率|查全率)|加权|多类|多分类|多标签|"
    r"训练|拟合|交叉验证|混合平均|阈值|概率|分组|筛选|过滤|去重|缺失|抽样|"
    r"(?:按|每个?|各个?|分别对)(?:标签|类别?)|正负两类|(?:平衡|均衡|平均)准确率|"
    r"正(?:例|类|样本)(?:为|是|=|:)?\s*[01]\s*(?:或|和|/|、)\s*[01]|"
    r"(?<![a-z])(?:macro|micro|weighted|multi[-_ ]?(?:class|label)|balanced|threshold|"
    r"(?:pre|re)?train(?:ing|ed)?|fit(?:ting)?|cross[-_ ]?validation|per[-_ ]?class|"
    r"probabilit(?:y|ies)|top[-_ ]?\d+)(?![a-z])")
_NEGATED = re.compile(
    r"不(?:要|是|用|需|必|要求|得|计算|作为)|无需|无须|禁止|勿|忽略|[仅只](?:解释|说明|介绍)|"
    r"(?<![a-z])(?:no|not|without|ignore|exclude)(?![a-z])")
_ACTION = re.compile(
    r"计算(?!机)|求出|统计|测算|评估|评测|输出|给出|求解|求取|实现|算出|打印|求(?=准确率|精确率|召回率|查[全准]率|f1)|"
    r"(?<![a-z])(?:calculate|compute|evaluate|determine|measure|report|print)(?![a-z])")
_CONTEXT = re.compile(
    r"二(?:元)?分类|分类(?:模型|器|实验|指标|评估|结果|准确率)|预测标签|真实标签|"
    r"binary[- ]classifi(?:cation|er)|y_true|y_pred")
_POS = r"(?:正(?:类|例|样本)(?:标签)?(?:值)?|positive(?:[ _-](?:class|label))?|pos_label)"
_ONE = r"([01])(?![\da-z_/]|\.\d)"
_FORWARD = re.compile(
    r"(?<![a-z_])" + _POS + r"\s{0,8}(?:标记为|定义为|设为|取值为|指定为|取|为|是|对应|用|=|:|is|as|\()?"
    r"\s{0,8}(?:标签|类别|class)?\s{0,8}" + _ONE)
_REVERSE = re.compile(
    r"(?<![\d./+-])" + _ONE +
    r"\s*(?:也|同样)?(?:作?为|是|对应|表示|代表|视为|定义为|标记为|当作|看作|设为|is|as|means|represents)\s*"
    r"(?:the )?" + _POS + r"(?![a-z_])")


def _columns(header):
    if (not isinstance(header, (list, tuple)) or len(header) != 2
            or not all(isinstance(name, str) for name in header)):
        raise ValueError("需要两列真实标签和预测标签")
    normalized = [name.strip().lower() for name in header]
    for actual, predicted in _HEADERS:
        if actual in normalized and predicted in normalized:
            return normalized.index(actual), normalized.index(predicted)
    raise ValueError("无法识别二分类表头")


def infer(statement, header, rows):
    """Only score clearly requested binary metrics, never infer the positive class."""
    if not isinstance(statement, str):
        return None
    text = unicodedata.normalize("NFKC", statement[:16000]).lower()
    text = re.sub(r"""["'“”‘’*\x60]""", "", text)
    if _AMBIGUOUS.search(text):
        return None
    clauses = [c for c in re.split(r"[。；;，,\n]", text) if any(p.search(c) for p in _METRICS.values())]
    if not clauses or any(_NEGATED.search(c) for c in clauses):
        return None
    metrics = [name for name, pattern in _METRICS.items() if pattern.search(text)]
    positive = set(_FORWARD.findall(text) + _REVERSE.findall(text))
    if metrics != ["accuracy"] and positive != {"1"}:
        return None
    if not (_CONTEXT.search(text) or positive or any(_ACTION.search(c) for c in clauses)):
        return None
    try:
        actual, predicted = _columns(header)
        rule = dict(classification=True, column=header[actual], prediction=header[predicted],
                    header=list(header), metrics=metrics)
        evaluate(rule, rows)
        return rule
    except ValueError:
        return None


def evaluate(rule, rows):
    """Return only requested ratios. Undefined denominators cannot be assumed to mean zero."""
    if not isinstance(rule, dict):
        raise ValueError("二分类规则有误")
    actual, predicted = _columns(rule.get("header"))
    metrics = rule.get("metrics")
    if (not metrics or not isinstance(metrics, (list, tuple))
            or any(not isinstance(k, str) or k not in LABELS for k in metrics)
            or not isinstance(rows, (list, tuple)) or not 1 <= len(rows) <= 10000):
        raise ValueError("二分类指标或样本数量有误")
    # Index by (truth, prediction) in that order, even for a reversed input header.
    counts = [[0, 0], [0, 0]]
    for row in rows:
        if (not isinstance(row, (list, tuple)) or len(row) != 2
                or any(not isinstance(v, str) or v.strip() not in ("0", "1") for v in row)):
            raise ValueError("真实标签与预测标签须为 0 或 1")
        counts[int(row[actual])][int(row[predicted])] += 1
    (tn, fp), (fn, tp) = counts
    ratios = {"accuracy": (tn + tp, len(rows)), "precision": (tp, tp + fp),
              "recall": (tp, tp + fn), "f1": (2 * tp, 2 * tp + fp + fn)}
    if any(ratios[k][1] == 0 for k in metrics):
        raise ValueError("所需二分类指标分母为零，无法确定题目采用的处理方式")
    return {k: Decimal(ratios[k][0]) / ratios[k][1] for k in metrics}


def variants(rule, rows, ix, n):
    """Two synthetic distributions distinguish swapped columns and majority-class shortcuts."""
    actual, _ = _columns(rule["header"])
    if ix not in (0, 1) or type(n) is not int or not 5 <= n <= 20:
        raise ValueError("复验组或样本参数有误")
    # Inputs are generated from scratch. No student row is copied into a hidden sample.
    counts = (n, 1, 2, 3) if ix == 0 else (2, n, n + 1, n - 2)
    pairs = (("1", "1"), ("0", "0"), ("0", "1"), ("1", "0"))
    return [list(pair if actual == 0 else pair[::-1]) for i in range(max(counts))
            for pair, count in zip(pairs, counts) if i < count]


def instruction(rule):
    positive = "" if rule["metrics"] == ["accuracy"] else "按题意将 1 视为正类。"
    return ("助手将独立运行交付源码。程序从项目根目录读取 " + rule.get("input", "输入表格") +
            "，按列名读取真实标签 " + rule["column"] + " 和预测标签 " + rule["prediction"] + "。"
            + positive + "请在 stdout 单独一行打印 CHANGKE_METRICS 后接空格和一个 JSON 对象，"
            "键必须包含 " + ", ".join(rule["metrics"]) + "，值用 0 到 1 的数值，保留计算精度。"
            "报告按题目要求逐项标注 指标名=实测值，使用小数并保留至少四位小数，避免百分数。"
            "禁止硬编码结果或仅打印输入示例。")
