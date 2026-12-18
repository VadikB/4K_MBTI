"""Исторический checksum без завершающего перевода строки. Только совместимость снимков."""
import hashlib
import json

def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()

def checksum(value):
    return hashlib.sha256(value if isinstance(value,bytes) else canonical(value)).hexdigest()
