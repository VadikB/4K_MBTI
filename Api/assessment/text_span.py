"""Точные полуоткрытые координаты исходного текста в символах Unicode."""


def extract(text, start, end):
    if type(start) is int and type(end) is int and 0 <= start < end <= len(text):
        return text[start:end]
    return None
