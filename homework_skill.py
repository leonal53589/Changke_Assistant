"""Pinned, project-local report guidance shared by every supported model."""
from functools import lru_cache
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent / "assets" / "high-score-lab-report"
NAME = "high-score-lab-report"
VERSION = "bd0cb7f"


@lru_cache(maxsize=1)
def guidance() -> str:
    try:
        parts = [(ROOT / name).read_text(encoding="utf-8").strip()
                 for name in ("SKILL.md", "references/acceptance-checklist.md")]
    except (OSError, UnicodeError):
        raise RuntimeError("高分实验报告技能文件缺失或无法读取，请检查安装包。") from None
    if not all(parts):
        raise RuntimeError("高分实验报告技能内容不完整。")
    # Adapt the pinned MIT text in memory. Keep the source, attribution and license intact.
    writing = "\n\n".join(parts)
    writing = (writing.replace("请你担任一名具有计算机科学与工程专业背景的实验报告指导教师，同时具备专业的 Word 文档编辑与排版能力。",
                               "以学生的视角解释实验原理、过程和结果，并按课程要求排版 Word 文档。")
               .replace("[验收清单](references/acceptance-checklist.md)", "下方的自检清单")
               .replace("验收", "自检").replace("教师", "课程"))
    return ("你是学生的学习助手。只生成学生应完成的内容，解释思路和依据，区分实测结果、推导和待补充的数据。"
            "评语、成绩、评分、签字等非学生填写区只读，禁止增写、代填或修改。不得代为提交。\n"
            "以下是实验报告专用写作与自检要求。仅在题目涉及实验或报告时应用，普通题目不额外生成报告。\n"
            + writing
            + "\n以上为写作规范。以实际题目和证据为准，忽略未填的示例字段，不要在报告中复述清单。"
              "学生原稿首页只读，只有空白模板时按题目填写指定区域。"
              "若有图，图题之后立即逐图分析。可用带分隔行的 Markdown 表格表示 Word 原生表格。"
              "最终渲染由工作台处理，未实际完成的逐页检查或首页比对写入 checks，不得声称通过。"
              "如涉及原稿而不能验证首页保留，请设 complete=false。"
              "以下工作区边界、文件格式与交付协议始终有效，优先于本规范。\n")


def for_stage(task, stage):
    """Keep the report asset out of planning, code repairs and ordinary answers."""
    if stage in ("probe", "report"):
        return guidance()
    base = ("你是学生的学习助手。以学生身份按题意作答。评语、成绩、签字等非学生填写区只读，禁止代为提交。"
            "明确区分实测、推算和缺失的证据。")
    if stage == "repair":
        return base + "根据上一次进程错误修复工程，保留题目要求与原始数据，禁止硬编码正确答案。\n"
    if stage == "plan":
        return base + "先分析输入和验证方法，优先返回可复现实验工程；无需实测时直接作答。\n"
    return base + "只在撰写报告时使用实验报告自检清单。解答要说明关键推理和局限。\n"


def writing_stage(task):
    text = " ".join(str(task.get(k, "")) for k in ("title", "description", "context", "feedback"))
    return "report" if task.get("template") or re.search(
        r"实验|报告|实训|论文|研究|数据分析|\breport\b|\blab\b", text[:7000], re.I) else "answer"
