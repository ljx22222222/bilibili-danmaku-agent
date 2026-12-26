"""弹幕文本清洗、分词和词频统计。

只做描述性统计，不做情感分类。jieba 词典可通过
``config/danmaku_user_words.txt`` 补充项目专有词，每行一个词。
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Iterable

import jieba

from src.storage.init_db import ROOT_DIR

USER_WORD_FILE = ROOT_DIR / "config" / "danmaku_user_words.txt"

# 高频但对词云主题解释价值较低的功能词。
# 注意：不过滤“哈哈”“2333”等弹幕文化词，它们本身可能是观众反应信号。
STOPWORDS = {
    "的", "了", "是", "我", "你", "他", "她", "它", "们", "这", "那", "就",
    "都", "也", "在", "有", "个", "和", "与", "及", "或", "但", "而", "却",
    "吧", "吗", "呢", "啊", "呀", "哦", "噢", "唔", "嗯", "唉", "嘛", "呗",
    "一个", "这个", "那个", "什么", "怎么", "为什么", "可以", "没有", "不是",
    "知道", "觉得", "真的", "还是", "就是", "这样", "那样", "现在", "时候",
    "自己", "大家", "我们", "你们", "他们", "因为", "所以", "如果", "然后",
    "已经", "一下", "还有", "这么", "那么", "这种", "那种", "这里", "那里",
}

# 单字弹幕中保留的高信息量词。
KEEP_SINGLE_TOKENS = {"草", "妙", "绝", "泪", "燃"}

TOKEN_PATTERN = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
URL_PATTERN = re.compile(r"https?://\S+|www\.\S+")

_jieba_initialized = False


def _init_jieba() -> None:
    global _jieba_initialized
    if _jieba_initialized:
        return

    # 常见 B 站观看反应词，避免被切成无意义单字。
    for word in (
        "前方高能",
        "名场面",
        "爷青回",
        "再来一遍",
        "哈哈哈",
        "哈哈哈哈",
        "沉浸式",
        "弹幕护体",
        "下次一定",
        "一键三连",
    ):
        jieba.add_word(word)

    if USER_WORD_FILE.exists():
        jieba.load_userdict(str(USER_WORD_FILE))

    _jieba_initialized = True


def clean_text(text: str) -> str:
    """清理 URL 和控制字符，保留 emoji、标点和数字等弹幕原始表达。"""
    text = URL_PATTERN.sub(" ", str(text or ""))
    return text.replace("\r", " ").replace("\n", " ").strip()


def tokenize_content(text: str) -> Iterable[str]:
    """分词并过滤低信息量 token。"""
    _init_jieba()
    text = clean_text(text)

    for raw_token in jieba.lcut(text, cut_all=False):
        token = raw_token.strip().lower()
        if not token or not TOKEN_PATTERN.search(token):
            continue
        if token in STOPWORDS:
            continue

        has_chinese = bool(re.search(r"[\u4e00-\u9fff]", token))
        if has_chinese:
            if len(token) < 2 and token not in KEEP_SINGLE_TOKENS:
                continue
        else:
            # 保留 666、2333 等长度至少为 3 的数字/字母反应词。
            if len(token) < 2 or (token.isdigit() and len(token) < 3):
                continue

        yield token


def count_words(contents: Iterable[str]) -> Counter:
    """统计弹幕正文词频。"""
    frequencies: Counter = Counter()
    for content in contents:
        frequencies.update(tokenize_content(content))
    return frequencies
