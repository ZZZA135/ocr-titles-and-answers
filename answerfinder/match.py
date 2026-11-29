"""题干模糊匹配 + 选项重排映射 + 把握度评估。

关键点：
1. 题干乱序 / 题号不同 / OCR 小误差 —— 用字符二元组 Dice + 编辑距离双指标比相似度；
2. 选项乱序 —— 答案一律换算成“正确选项的文字”，再拿文字回查用户卷面上的选项；
3. 把握度 —— 只有“题干、选项、答案落点”三件事都对得上，才认为这条结果可信；
   界面上只展示把握度 >= 95% 的结果，宁可空着也不给错答案。
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from .parse import (
    OPTION_LETTERS,
    Question,
    _as_lines,
    _detect_option,
    _join_text,
    _normalize_line,
    _split_multi_options,
    _strip_answer,
)

# 界面上只展示把握度不低于这个值的结果
MIN_CONFIDENCE = 0.95

_QTYPE_WORDS = re.compile(
    r"(单项|多项|不定项|单选|多选|判断|填空|简答|问答|案例分析)?题?|"
    r"单项选择|多项选择|不定项选择"
)
_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fff]+")
# 题号必须带着真正的分隔符（"21." "(3)" "3【单选题】"），
# 否则 "3/16" 这种分数选项会被当成题号 3 吃掉，1/16 和 3/16 就分不开了。
_LEAD_NUM_RE = re.compile(
    r"^(?:第\s*)?[\(（]?\d{1,3}\s*(?:[\)）]\s*|[\.、．,，:：]\s*|[【\[])")


def normalize_text(s: str, strip_number: bool = True) -> str:
    """去掉题号、题型词、标点、空白，只留“可比较的字”。

    strip_number=False 用于选项正文/答案正文：那里的前导数字（"3/16"、"0"）是内容，不能当题号删。
    """
    s = unicodedata.normalize("NFKC", str(s or ""))
    s = s.lower()
    if strip_number:
        s = _LEAD_NUM_RE.sub("", s)
    s = re.sub(r"(单项选择|多项选择|不定项选择|单选题|多选题|判断题|填空题|简答题|问答题|案例分析题)", "", s)
    s = _PUNCT_RE.sub("", s)
    return s


def _bigrams(s: str) -> set:
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}


def similarity(a: str, b: str) -> float:
    """0~1 的相似度，兼顾词序与字面片段。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    if len(a) > 2 and len(b) > 2:
        ga, gb = _bigrams(a), _bigrams(b)
        dice = 2 * len(ga & gb) / (len(ga) + len(gb))
    else:
        dice = seq
    score = max(seq, dice)
    if a in b or b in a:
        score = max(score, 0.98 * min(len(a), len(b)) / max(len(a), len(b)))
    return min(score, 1.0)


def split_question(text: str) -> tuple[str, Dict[str, str]]:
    """把用户粘贴的题目拆成题干 + 选项（选项顺序原样保留）。"""
    stem_parts: List[str] = []
    options: Dict[str, str] = {}
    expected = 0
    started = False
    for raw_line in _as_lines(text):
        line = _normalize_line(raw_line)
        if not line:
            continue
        for piece in _split_multi_options(line):
            content, letters, _ = _strip_answer(piece)
            if not content.strip():
                continue
            letter, body = _detect_option(content, expected)
            if letter is not None:
                started = True
                options[letter] = re.sub(r"(?:[√✓✔]|（正确）|\(正确\))$", "", body).strip()
                expected = OPTION_LETTERS.find(letter) + 1
            elif started and options:
                last = list(options)[-1]
                options[last] = _join_text(options[last], content.strip())
            else:
                stem_parts.append(content.strip())
    return _join_text_lines(stem_parts), options


def _join_text_lines(parts: List[str]) -> str:
    out = ""
    for p in parts:
        out = _join_text(out, p)
    return out


def _option_set_similarity(user_opts: Dict[str, str], key_opts: Dict[str, str]) -> Optional[float]:
    if not user_opts or not key_opts:
        return None
    A = {normalize_text(v, strip_number=False) for v in user_opts.values() if v}
    B = {normalize_text(v, strip_number=False) for v in key_opts.values() if v}
    if not A or not B:
        return None
    return 2 * len(A & B) / (len(A) + len(B))


def answer_texts(q: Question) -> List[str]:
    """多选答案用全角“；”分隔（导入时就是用这个拼的）。

    不能按半角“;”拆：基因型/频率类的选项正文本身就带分号
    （“AA:0.25;Aa:0.50;aa:0.25”），一拆就碎成三截、每截都去撞选项，必错。
    """
    if not q.answer_text:
        return []
    parts = re.split(r"；", q.answer_text)
    if len(parts) == 1:
        return [q.answer_text.strip()] if q.answer_text.strip() else []
    return [t.strip() for t in parts if t.strip()]


def map_answer_detail(
    question: Question,
    user_options: Optional[Dict[str, str]],
    threshold: float = 0.60,
) -> Tuple[Optional[List[str]], float]:
    """把答案原文落到用户卷面的选项上。

    返回 (字母列表, 落点把握度)：
      1.0  只有一个选项和答案文字完全一致（或去掉标点后一致）
      0.9  最像的那个选项明显比第二名像，但有个别字差异（OCR 掉字）
      0.55 有两个选项几乎一样像，分不清是哪一个
      0.0  一个都对不上（或答案里没有文字）
    user_options 为空时返回 (None, 1.0)：没给选项，就没有“落错字母”的风险。
    """
    if not user_options:
        return None, 1.0
    texts = answer_texts(question)
    if not texts:
        return None, 0.0
    matched: List[str] = []
    qualities: List[float] = []
    for text in texts:
        n_text = normalize_text(text, strip_number=False)
        raw_text = text.strip()
        scored: List[Tuple[float, str, float]] = []
        for letter, opt_text in user_options.items():
            opt = (opt_text or "").strip()
            if not opt:
                continue
            if raw_text and opt == raw_text:
                scored.append((1.0, letter, 1.0))
                continue
            s = similarity(n_text, normalize_text(opt, strip_number=False)) if n_text else 0.0
            raw = difflib.SequenceMatcher(None, raw_text, opt).ratio() if raw_text else 0.0
            scored.append((s, letter, raw))
        if not scored:
            return None, 0.0
        scored.sort(key=lambda x: (-x[0], -x[2], OPTION_LETTERS.find(x[1])))
        best_s, best_letter, best_raw = scored[0]
        if best_s < threshold:
            return None, 0.0
        rival = scored[1] if len(scored) > 1 else None
        best_opt = (user_options.get(scored[0][1]) or "").strip()
        # 命中的选项比答案长出一大截 —— 多半是两个选项被 OCR 粘在一起了（“3/16 1/64 D 0 1/16”），
        # 这时“1/16 出现在 B 里”并不代表 B 就是答案，宁可判成没把握。
        merged = (best_raw < 0.999 and len(normalize_text(best_opt, strip_number=False)) >
                  max(len(n_text) * 1.6, len(n_text) + 10))
        # 两个选项几乎一样像 —— 分不清就不要硬给字母
        if rival is not None and best_raw < 0.999 and (best_s - rival[0]) < 0.03 and rival[0] >= threshold:
            quality = 0.55
        elif merged:
            quality = 0.55
        elif best_s >= 0.999 or best_raw >= 0.999:
            quality = 1.0
        elif best_s >= 0.92:
            quality = 0.9
        else:
            quality = 0.6
        matched.append(best_letter)
        qualities.append(quality)
    letters = sorted(set(matched), key=OPTION_LETTERS.find)
    return letters, min(qualities)


def map_answer_to_user_options(
    question: Question,
    user_options: Optional[Dict[str, str]],
    threshold: float = 0.60,
) -> Optional[List[str]]:
    """兼容旧接口：只返回字母列表，找不到返回 None。"""
    letters, quality = map_answer_detail(question, user_options, threshold)
    if not letters or quality <= 0:
        return None
    return letters


@dataclass
class ScanHit:
    question: Question
    score: float                    # 把握度（0~1），界面上按 95% 截断
    stem_score: float
    option_score: Optional[float]
    user_options: Dict[str, str] = field(default_factory=dict)
    answer_letters: Optional[List[str]] = None   # 在用户选项里对应的字母
    map_quality: float = 0.0

    @property
    def percent(self) -> int:
        return int(round(self.score * 100))


def _confidence(stem: float, opts: Optional[float], map_quality: float,
                has_user_options: bool) -> float:
    """把三个信号合成一个“这条答案可以信”的把握度。

    - 题干像到 99% 以上、选项对得上、答案文字唯一落在某个选项上 —— 才算 95%+；
    - 用户没贴选项时不做选项惩罚（只比题干），但也不会给出字母；
    - 答案文字对不上任何选项时扣分 —— 说明要么题干不是这道题，要么 OCR 把选项认坏了。
    """
    opt_factor = 1.0 if opts is None else 0.9 + 0.1 * opts
    map_factor = 1.0 if not has_user_options else 0.75 + 0.25 * map_quality
    return max(0.0, min(1.0, stem * opt_factor * map_factor))


def find_matches(
    query: str,
    questions: Iterable[Question],
    top_n: int = 3,
    threshold: float = 0.0,
) -> List[ScanHit]:
    user_stem, user_opts = split_question(query)
    norm_query = normalize_text(user_stem)
    if not norm_query:
        return []
    query_grams = _bigrams(norm_query) if len(norm_query) >= 8 else None
    hits: List[ScanHit] = []
    for q in questions:
        norm_key = getattr(q, "_norm_stem", None)
        if norm_key is None:
            norm_key = normalize_text(q.stem)
            try:
                q._norm_stem = norm_key
            except Exception:
                pass
        if not norm_key:
            continue
        # 便宜的预筛：题干字面几乎不重叠的直接跳过（长题库里能省一个数量级的时间）
        if query_grams is not None and len(norm_key) >= 8:
            key_grams = getattr(q, "_norm_grams", None)
            if key_grams is None:
                key_grams = _bigrams(norm_key)
                try:
                    q._norm_grams = key_grams
                except Exception:
                    pass
            shared = len(query_grams & key_grams)
            if shared / max(1, len(query_grams)) < 0.34:
                continue
        stem_score = similarity(norm_query, norm_key)
        if stem_score < 0.30:
            continue
        option_score = _option_set_similarity(user_opts, q.options)
        letters, map_quality = map_answer_detail(q, user_opts)
        total = _confidence(stem_score, option_score, map_quality, bool(user_opts))
        if total >= threshold:
            hits.append(ScanHit(q, total, stem_score, option_score, user_opts,
                                letters, map_quality))
    hits.sort(key=lambda h: (-h.score, -h.stem_score))
    return hits[:top_n]
