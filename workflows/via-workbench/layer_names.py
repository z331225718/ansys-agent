"""按层表中的原名解析出线层、背钻层和参考层，不猜测明确写出的前后缀。"""

import re


# 层号必须从名称开头或一个分隔符之后开始，避免将 SIGNAL3 识别为 L3。
_NUMBER = re.compile(r"(?<![a-z0-9])l(?:ayer)?[ _-]?([0-9]+)")


def _parts(text):
    tokens = list(_NUMBER.finditer(text))
    if len(tokens) != 1:
        return None
    token = tokens[0]
    return text[:token.start()], token[1].lstrip("0") or "0", text[token.end():]


def candidates(value, names) -> list[str]:
    """按实际层序返回最高优先级的全部候选。仅纯层号可省略原名中的其他内容。"""
    if not isinstance(value, str) or not value.strip():
        return []
    query = value.strip()
    folded = query.casefold()
    parts = _parts(folded)
    exact, insensitive, numbered = [], [], []
    for name in names:
        if not isinstance(name, str) or not name.strip():
            continue
        text = name.strip().casefold()
        if name == query:
            exact.append(name)
        elif text == folded:
            insensitive.append(name)
        elif parts is not None:
            other = _parts(text)
            if other and (other == parts or (not parts[0] and not parts[2] and parts[1] == other[1])):
                numbered.append(name)
    return exact or insensitive or numbered


def resolve(value, names, *, label="层名", required=True) -> str:
    """返回叠层中的实际名称。可选项无匹配时原样保留，多个候选仍需人工指定。"""
    found = candidates(value, names)
    if len(found) == 1:
        return found[0]
    if found:
        raise ValueError(f"{label}“{value}”对应多个层，请指定完整层名，可选 {'、'.join(found)}")
    if not required:
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"请填写{label}")
    raise ValueError(f"叠层中未找到{label}“{value}”，请核对完整层名")
