"""把握度（95% 门槛）与几类“看起来像题号/像答案”的数值的回归测试。

背景（真实卷面）：
- 遗传学的选项大量是分数（1/130、3/16、1/1600），“1/100” 不能被当成页码；
- 基因型选项本身带半角分号（AA:0.25;Aa:0.50;aa:0.25），不能被多选答案的分隔符切碎；
- 1/16 和 3/16 去掉“1/”“3/”就撞车了，归一化时不能把选项开头的数字当题号删掉；
- 超星 mooc1 卷面的选项字母画在圆圈里，OCR 经常整个吃掉一个字母，正文粘到上一个选项。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from answerfinder.match import (
    MIN_CONFIDENCE,
    answer_texts,
    find_matches,
    map_answer_to_user_options,
    normalize_text,
)
from answerfinder.parse import Question, parse_questions


def q(qno, stem, options, letter, atext):
    return Question(qno=qno, stem=stem, options=options, answer_letter=letter, answer_text=atext)


def probe(question):
    return question.stem + "\n" + "\n".join(f"{k}. {v}" for k, v in question.options.items() if v)


# ---------- 分数选项不能被当页码删掉 ----------

Q_FRACTION = [
    "1.（单选题，5.2分）",
    "在一个10万人的城镇中普查遗传病时，发现10例",
    "白化病患者（6男4女），由此可估算出这个群体",
    "的白化病基因频率为",
    "A",
    "1/50",
    "B.",
    "1/10000",
    "1/100",
    "D.",
    "1/250",
    "E.",
    "1/5000",
    "教师批阅",
    "正确答案C,我的答案：C得5.2 AI讲解",
]


def test_fraction_options_survive_page_number_filter():
    qq = parse_questions(Q_FRACTION)[0]
    assert qq.options == {"A": "1/50", "B": "1/10000", "C": "1/100", "D": "1/250", "E": "1/5000"}
    assert qq.answer_letter == "C"
    assert qq.answer_text == "1/100"


def test_page_number_strip_is_still_dropped():
    lines = ["第 3 页 共 20 页", "1. 题干内容", "A. 甲", "B. 乙", "C. 丙", "D. 丁", "E. 戊"]
    qq = parse_questions(lines)[0]
    assert qq.stem == "题干内容"
    assert len(qq.options) == 5


# ---------- 题干以 "AA的…" 换行开头时，不能被当成选项 A ----------

def test_stem_starting_with_genotype_is_not_option_a():
    lines = [
        "14.（单选题，5.3分）",
        "在某个群体中，一个单核苷酸多态性(SNP)位点",
        "AA的基因型频率为64%、AG为32%、GG为4%，",
        "则等位基因A的为",
        "A.",
        "0.80",
        "B.",
        "0.36",
        "C.",
        "0.90",
        "D.",
        "0.16",
        "E.",
        "0.64",
        "正确答案A，我的答案：A 得 5.3分",
    ]
    qq = parse_questions(lines)[0]
    assert "GG为4%" in qq.stem
    assert qq.options["A"] == "0.80"
    assert qq.answer_letter == "A"
    assert qq.answer_text == "0.80"


# ---------- 网页卷面：字母被圆圈吃掉，正文要补回字母 ----------

def test_missing_option_letter_in_web_quiz_is_recovered():
    lines = [
        "7.（单选题）基因库是指",
        "A一个生殖细胞中所含有的全部遗传信息",
        "B有性生殖的所有生物的全部遗传信息",
        "C一个个体细胞中所含有的全部遗传信息",
        "D有性生殖群体中某个性状的全部遗传信息",
        "一个有性生殖的群体所含有的全部遗传信息",
        "8.（单选题）",
        "下一题题干",
        "A甲",
        "B乙",
        "C丙",
        "D丁",
        "E戊",
    ]
    qs = parse_questions(lines)
    assert qs[0].options["E"] == "一个有性生殖的群体所含有的全部遗传信息"
    assert len(qs[0].options) == 5


def test_wrapped_option_line_is_not_split():
    """上一题的选项折行时，下一行不是新选项。"""
    lines = [
        "1. 关于心力衰竭的治疗，下列说法正确的是（ ）",
        "A. 所有患者都应立即使用利尿剂",
        "B. 血管紧张素转换酶抑制剂可改善预后，但需要监测",
        "肾功能和血钾",
        "C. 洋地黄适用于所有心衰患者",
        "D. β受体阻滞剂急性期首选",
    ]
    qq = parse_questions(lines)[0]
    assert "监测肾功能和血钾" in qq.options["B"]
    assert len(qq.options) == 4


# ---------- 数值型选项的归一化 ----------

def test_numeric_options_are_not_conflated_by_question_number_stripping():
    assert normalize_text("3/16", strip_number=False) != normalize_text("1/16", strip_number=False)
    assert normalize_text("3/16", strip_number=False) == "316"
    assert normalize_text("1/16", strip_number=False) == "116"
    # 题干仍然要能去掉题号
    assert normalize_text("21. 题干内容") == "题干内容"


def test_fraction_answer_maps_to_right_letter():
    key = q("9", "姨表兄妹x连锁基因的近婚系数是",
            {"A": "1/16", "B": "1/64", "C": "0", "D": "3/16", "E": "1/8"}, "D", "3/16")
    user = {"A": "3/16", "B": "1/8", "C": "1/16", "D": "1/64", "E": "0"}
    assert map_answer_to_user_options(key, user) == ["A"]


# ---------- 基因型选项里的半角分号 ----------

def test_answer_text_with_semicolons_is_one_answer():
    key = q("2", "下列处于遗传平衡状态的群体是",
            {"A": "AA:0.25;Aa:0.50;aa:0.25"}, "A", "AA:0.25;Aa:0.50;aa:0.25")
    assert answer_texts(key) == ["AA:0.25;Aa:0.50;aa:0.25"]
    user = {"A": "AA:0.75;Aa:0.25;aa:0", "B": "AA:0.25;Aa:0.50;aa:0.25"}
    assert map_answer_to_user_options(key, user) == ["B"]


# ---------- 把握度 ----------

def _bank():
    return [
        q("1", "姑表兄妹常染色体基因的近婚系数是",
          {"A": "3/16", "B": "1/64", "C": "1/16", "D": "0", "E": "1/8"}, "C", "1/16"),
        q("2", "下列处于遗传平衡状态的群体是",
          {"A": "AA:0.25;Aa:0.50;aa:0.25", "B": "AA:0.30;Aa:0.50;aa:0.20",
           "C": "AA:0.20;Aa:0.60;aa:0.20", "D": "AA:0.50;Aa:0.50;aa:0.50",
           "E": "AA:0.75;Aa:0.25;aa:0"}, "A", "AA:0.25;Aa:0.50;aa:0.25"),
    ]


def test_exact_lookup_is_full_confidence():
    bank = _bank()
    user = {"A": "1/8", "B": "1/64", "C": "1/16", "D": "0", "E": "3/16"}
    text = "姑表兄妹常染色体基因的近婚系数是\n" + "\n".join(f"{k}. {v}" for k, v in user.items())
    hits = find_matches(text, bank)
    assert hits[0].question.qno == "1"
    assert hits[0].score >= MIN_CONFIDENCE
    assert hits[0].answer_letters == ["C"]


def test_merged_option_is_not_high_confidence():
    """E 的字母被吃掉、正文粘到 D 上时，不能拿 95% 去糊弄用户。"""
    bank = _bank()
    user = {"A": "1/8", "B": "3/16", "C": "1/64", "D": "0 1/16"}
    text = "姑表兄妹常染色体基因的近婚系数是\n" + "\n".join(f"{k}. {v}" for k, v in user.items())
    hits = find_matches(text, bank)
    assert not hits or hits[0].score < MIN_CONFIDENCE


def test_different_stem_only_is_not_high_confidence():
    """题干都不一样（三级亲属的亲缘系数 vs 姑表兄妹的近婚系数）时不能给 95%。"""
    bank = _bank()
    user = {"A": "1/8", "B": "3/16", "C": "1/64", "D": "1/16"}
    text = "三级亲属的亲缘系数是\n" + "\n".join(f"{k}. {v}" for k, v in user.items())
    assert not find_matches(text, bank) or find_matches(text, bank)[0].score < MIN_CONFIDENCE
