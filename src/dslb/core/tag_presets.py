"""内置标签预设（按内容分类分组）+ 标签规范化。"""
from __future__ import annotations

import re

COMMON_GROUP: tuple[str, list[str]] = ("整理", ["收藏", "喜欢", "待整理", "重要"])

# 0.30.1：主体库「继续观看·阅读·收听」的音频范围。普通 music 不进入；
# 同一音乐分类里明确标为有声书/播客/广播剧等内容才进入继续视图。
AUDIO_CONTINUE_TAGS: tuple[str, ...] = (
    "有声书", "有声小说", "有声剧", "广播剧", "听书",
    "播客", "播客节目", "audiobook", "audio book", "podcast", "spoken word",
)

TAG_PRESETS: dict[str, list[tuple[str, list[str]]]] = {
    "anime": [
        ("状态", ["在看", "想看", "已看完", "弃坑", "等下一季"]),
        ("题材", ["热血", "奇幻", "科幻", "恋爱", "日常", "治愈", "搞笑", "悬疑", "运动", "机战", "历史"]),
        ("规格", ["中字", "双语", "1080P", "4K", "合集", "单集"]),
    ],
    "movie": [
        ("状态", ["想看", "已看", "想重看", "经典"]),
        ("类型", ["动作", "喜剧", "爱情", "科幻", "奇幻", "悬疑", "犯罪", "恐怖", "剧情", "动画", "纪录片", "战争", "历史", "家庭", "冒险"]),
        ("规格", ["中字", "双语", "1080P", "4K", "蓝光"]),
    ],
    "series": [
        ("状态", ["在看", "想看", "已看完", "弃坑", "等下一季"]),
        ("题材", ["剧情", "悬疑", "犯罪", "科幻", "奇幻", "历史", "家庭", "喜剧", "动作", "爱情", "纪录片"]),
        ("规格", ["中字", "双语", "1080P", "4K", "合集", "单集"]),
    ],
    "home_video": [
        ("场景", ["旅行", "家庭", "日常", "聚会", "宠物", "运动", "演出", "孩子", "美食"]),
        ("来源", ["手机", "相机", "无人机", "运动相机", "录屏"]),
        ("整理", ["待剪辑", "已剪辑", "成片"]),
    ],
    "photo": [
        ("主题", ["人像", "风景", "美食", "宠物", "街拍", "建筑", "夜景", "旅行", "家庭", "活动", "截图"]),
        ("来源", ["手机", "相机", "截图", "网络", "扫描"]),
        ("整理", ["原片", "已修", "精选", "待整理"]),
    ],
    "manga": [
        ("状态", ["在读", "想看", "已读完", "弃坑", "等更"]),
        ("题材", ["热血", "恋爱", "治愈", "搞笑", "悬疑", "科幻", "奇幻", "日常", "运动", "恐怖"]),
        ("版本", ["汉化", "官方中文", "生肉", "单行本", "连载", "短篇"]),
    ],
    "novel": [
        ("状态", ["在读", "想看", "已读完", "弃坑", "等更"]),
        ("题材", ["玄幻", "奇幻", "武侠", "仙侠", "都市", "历史", "科幻", "悬疑", "推理", "言情", "轻小说", "文学"]),
        ("来源", ["正版电子书", "网络连载", "本地文本"]),
    ],
    "book": [
        ("状态", ["想读", "在读", "已读", "弃读", "工具书"]),
        ("领域", ["文学", "历史", "哲学", "社科", "科普", "技术", "商业", "心理", "传记", "教材", "艺术"]),
        ("来源", ["纸质扫描", "电子书"]),
    ],
    "music": [
        ("节目类型", ["有声书", "有声小说", "广播剧", "播客"]),
        ("风格", ["流行", "摇滚", "民谣", "电子", "说唱", "爵士", "古典", "OST", "古风"]),
        ("语言", ["国语", "粤语", "日语", "英语", "纯音乐"]),
        ("场景", ["通勤", "专注", "运动", "助眠", "治愈", "怀旧"]),
        ("质量", ["无损", "320K", "专辑", "单曲", "现场"]),
    ],
    "docs": [
        ("类型", ["论文", "教程", "手册", "笔记", "课件", "报告", "标准", "法规", "合同", "模板"]),
        ("状态", ["待读", "在读", "已读", "参考", "归档"]),
        ("领域", ["编程", "设计", "数学", "语言", "科学", "商业", "生活", "考试"]),
    ],
}

_SPACES_RE = re.compile(r"\s+")
MAX_TAG_LEN = 40


def normalize_tag(name: str) -> str:
    """去掉首尾空白、把连续空白折叠成一个空格；限制最大长度。"""
    text = _SPACES_RE.sub(" ", str(name).strip())
    if len(text) > MAX_TAG_LEN:
        text = text[:MAX_TAG_LEN].rstrip()
    return text


def normalize_tag_list(names) -> list[str]:
    """规范化并去重（大小写不敏感），保留首次出现的写法与顺序。"""
    if isinstance(names, str):
        names = re.split(r"[,，]", names)
    out: list[str] = []
    seen: set[str] = set()
    for raw in names or []:
        text = normalize_tag(raw)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def apply_batch_tags(current, add=(), remove=()) -> list[str]:
    """批量编辑的标签语义：保留每条原有标签与顺序，新增去重，移除只剔除已存在的标签。"""
    names = normalize_tag_list(current or [])
    keys = {name.casefold() for name in names}
    for name in normalize_tag_list(add or []):
        key = name.casefold()
        if key not in keys:
            names.append(name)
            keys.add(key)
    removed = {name.casefold() for name in normalize_tag_list(remove or [])}
    return [name for name in names if name.casefold() not in removed]


def groups_for_kind(kind: str) -> list[tuple[str, list[str]]]:
    """某分类在导入弹窗里展示的基础标签分组：通用组 + 该分类专属组。"""
    groups: list[tuple[str, list[str]]] = [("通用", list(COMMON_GROUP[1]))]
    for group, tags in TAG_PRESETS.get(kind, []):
        groups.append((group, list(tags)))
    return groups


def preset_names_for(kind: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for _group, tags in groups_for_kind(kind):
        for tag in tags:
            key = tag.casefold()
            if key not in seen:
                seen.add(key)
                names.append(tag)
    return names


def preset_name_set(kind: str) -> set[str]:
    return {name.casefold() for name in preset_names_for(kind)}


def match_preset(tag: str, names: list[str]) -> str | None:
    """在预设里按大小写不敏感找同名标签，返回预设里的规范写法。"""
    key = tag.casefold()
    for name in names:
        if name.casefold() == key:
            return name
    return None
