import re

def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())

def _stem(word: str) -> str:
    """Грубое отсечение русских падежных окончаний для сравнения слов."""
    word = word.lower().replace("ё", "е")
    endings = (
        "иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими",
        "ов", "ев", "ей", "ой", "ий", "ый", "ая", "яя", "ое", "ее", "ые", "ие",
        "ам", "ям", "ах", "ях", "ом", "ем", "ую", "юю", "ого", "его",
        "а", "я", "о", "е", "у", "ю", "ы", "и", "ь", "й"
    )
    for end in endings:
        if len(word) > len(end) + 2 and word.endswith(end):
            return word[:-len(end)]
    return word

def check_year(user_year: int, correct_year: int, tolerance: int = 0) -> bool:
    return abs(user_year - correct_year) <= tolerance

def check_event(user_text: str, keywords: list[str]) -> bool:
    user_norm = normalize(user_text)
    user_words = user_norm.split()
    user_stems = {_stem(w) for w in user_words if len(w) >= 3}

    for kw in keywords:
        if not kw.strip():
            continue
        kw_norm = normalize(kw)
        if kw_norm in user_norm:
            return True

        kw_words = [w for w in kw_norm.split() if len(w) >= 3]
        if kw_words and all(_stem(w) in user_stems for w in kw_words):
            return True

    return False

def parse_year(text: str):
    m = re.search(r"\b(\d{3,4})\b", text)
    return int(m.group(1)) if m else None

def plural_points(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} балл"
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return f"{n} балла"
    return f"{n} баллов"