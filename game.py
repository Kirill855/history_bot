import re

def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())

def check_year(user_year: int, correct_year: int, tolerance: int = 0) -> bool:
    return abs(user_year - correct_year) <= tolerance

def check_event(user_text: str, keywords: list[str]) -> bool:
    u = normalize(user_text)
    return any(normalize(kw) in u for kw in keywords if kw.strip())

def parse_year(text: str):
    m = re.search(r"\b(1\d{3}|20\d{2})\b", text)
    return int(m.group(1)) if m else None

def plural_points(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} балл"
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return f"{n} балла"
    return f"{n} баллов"