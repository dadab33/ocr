"""Configuration-driven classification and field extraction."""

from __future__ import annotations

from datetime import datetime
import json
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any
import uuid


DATE_RE = re.compile(r"(?<!\d)(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{2}-\d{2})(?!\d)")
SPACED_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[\s./-]+(\d{1,2})[\s./-]+(\d{2,4})(?!\d)")
TOKEN_RE = re.compile(r"[a-z0-9]+")
STOP_WORDS = {
    "avec", "dans", "des", "du", "elle", "en", "et", "il", "la", "le", "les",
    "leur", "mais", "mon", "ou", "par", "pour", "que", "qui", "sur", "une", "un",
    "the", "and", "for", "from", "with", "this", "that", "document", "page",
}


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(char for char in value if not unicodedata.combining(char))
    return " ".join(TOKEN_RE.findall(value.casefold()))


def _normalize_with_offsets(value: str) -> tuple[str, list[int]]:
    """Normalize a line while retaining offsets back to the original Unicode string."""
    output: list[str] = []
    offsets: list[int] = []
    for raw_index, original in enumerate(value):
        decomposed = unicodedata.normalize("NFKD", original)
        for character in decomposed:
            if unicodedata.combining(character):
                continue
            for lowered in character.casefold():
                if lowered.isalnum():
                    output.append(lowered)
                    offsets.append(raw_index)
                elif output and output[-1] != " ":
                    output.append(" ")
                    offsets.append(raw_index)
    if output and output[-1] == " ":
        output.pop()
        offsets.pop()
    return "".join(output), offsets


def slugify(value: str) -> str:
    return "-".join(normalize(value).split())[:64] or f"document-{uuid.uuid4().hex[:8]}"


def default_types() -> list[dict[str, Any]]:
    return [
        {
            "id": "carte-identite-fr",
            "name": "Carte d’identité française",
            "description": "Première fiche de démonstration — recto/verso, anciens et nouveaux formats.",
            "keywords": [
                "carte nationale d'identite", "carte nationale d’identité", "republique francaise",
                "identity card", "national identity card", "nom surname", "date of birth",
            ],
            "exclude_keywords": [],
            "threshold": 0.22,
            "fields": [
                {"id": "nom", "name": "Nom", "strategy": "label", "aliases": ["NOM DE FAMILLE", "FAMILY NAME", "SURNAME", "SUMAME", "NOM"]},
                {"id": "prenoms", "name": "Prénoms", "strategy": "label", "aliases": ["PRÉNOMS", "PRENOMS", "GIVEN NAMES"]},
                {"id": "date_naissance", "name": "Date de naissance", "strategy": "date", "aliases": ["DATE DE NAISSANCE", "DATE DE NAISS", "DATE OF BIRTH", "NÉ(E) LE", "NE(E) LE"]},
                {"id": "lieu_naissance", "name": "Lieu de naissance", "strategy": "label", "aliases": ["LIEU DE NAISSANCE", "PLACE OF BIRTH"]},
                {"id": "nationalite", "name": "Nationalité", "strategy": "label", "aliases": ["NATIONALITÉ", "NATIONALITE", "NATIONALITY"]},
                {"id": "sexe", "name": "Sexe", "strategy": "label", "aliases": ["SEXE", "SEX"]},
                {"id": "numero_document", "name": "Numéro du document", "strategy": "label", "aliases": ["N° DU DOCUMENT", "NUMÉRO DU DOCUMENT", "DOCUMENT NO", "CARD NUMBER"]},
                {"id": "date_expiration", "name": "Date d’expiration", "strategy": "date", "aliases": ["DATE D'EXPIRATION", "DATE D’EXPIRATION", "DATE OF EXPIRY", "EXPIRY DATE", "EXPIRES"]},
            ],
        }
    ]


def validate_types(types: Any) -> list[dict[str, Any]]:
    if not isinstance(types, list):
        raise ValueError("La liste des types doit être un tableau.")
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in types:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name", "")).strip()[:100]
        if not name:
            continue
        type_id = slugify(str(raw.get("id") or name))
        if type_id in seen:
            raise ValueError(f"Identifiant de type en double : {type_id}")
        seen.add(type_id)
        fields: list[dict[str, Any]] = []
        field_ids: set[str] = set()
        for field in raw.get("fields", []):
            if not isinstance(field, dict):
                continue
            field_name = str(field.get("name", "")).strip()[:100]
            if not field_name:
                continue
            field_id = slugify(str(field.get("id") or field_name)).replace("-", "_")
            if field_id in field_ids:
                raise ValueError(f"Champ en double dans {name} : {field_id}")
            field_ids.add(field_id)
            strategy = str(field.get("strategy", "label")).lower()
            if strategy not in {"label", "date", "regex"}:
                raise ValueError(f"Méthode d’extraction inconnue pour {field_name}.")
            pattern = str(field.get("pattern", ""))[:500]
            if strategy == "regex":
                if not pattern:
                    raise ValueError(f"Le champ {field_name} nécessite une expression régulière.")
                try:
                    re.compile(pattern, re.IGNORECASE | re.MULTILINE)
                except re.error as error:
                    raise ValueError(f"Expression régulière invalide pour {field_name} : {error}") from error
            aliases = field.get("aliases", [])
            if isinstance(aliases, str):
                aliases = re.split(r"[,\n]", aliases)
            aliases = [str(alias).strip()[:100] for alias in aliases if str(alias).strip()][:30]
            fields.append({
                "id": field_id,
                "name": field_name,
                "strategy": strategy,
                "aliases": aliases,
                "pattern": pattern,
                "required": bool(field.get("required", False)),
                "normalizer": str(field.get("normalizer", "trim")) if field.get("normalizer") in {"trim", "uppercase", "digits", "date_iso"} else "trim",
            })
        keywords = raw.get("keywords", [])
        excludes = raw.get("exclude_keywords", [])
        if isinstance(keywords, str):
            keywords = re.split(r"[,\n]", keywords)
        if isinstance(excludes, str):
            excludes = re.split(r"[,\n]", excludes)
        try:
            threshold = float(raw.get("threshold", 0.28))
        except (ValueError, TypeError):
            threshold = 0.28
        cleaned.append({
            "id": type_id,
            "name": name,
            "description": str(raw.get("description", ""))[:500],
            "keywords": [str(term).strip()[:100] for term in keywords if str(term).strip()][:100],
            "exclude_keywords": [str(term).strip()[:100] for term in excludes if str(term).strip()][:100],
            "threshold": min(0.95, max(0.05, threshold)),
            "fields": fields,
        })
    return cleaned


class LocalRepository:
    """Stores only local configuration and explicitly selected OCR training examples."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.types_path = self.data_dir / "document_types.json"
        self.examples_path = self.data_dir / "training_examples.json"
        self.lock = threading.RLock()
        if not self.types_path.exists():
            self._write(self.types_path, default_types())
        if not self.examples_path.exists():
            self._write(self.examples_path, [])

    @staticmethod
    def _write(path: Path, value: Any) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)

    def get_types(self) -> list[dict[str, Any]]:
        with self.lock:
            try:
                return validate_types(json.loads(self.types_path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError, ValueError):
                return default_types()

    def save_type(self, value: dict[str, Any]) -> list[dict[str, Any]]:
        with self.lock:
            types = self.get_types()
            type_id = slugify(str(value.get("id") or value.get("name", "")))
            value = dict(value)
            value["id"] = type_id
            replaced = False
            for index, current in enumerate(types):
                if current["id"] == type_id:
                    types[index] = value
                    replaced = True
                    break
            if not replaced:
                types.append(value)
            validated = validate_types(types)
            self._write(self.types_path, validated)
            return validated

    def delete_type(self, type_id: str) -> list[dict[str, Any]]:
        with self.lock:
            types = [item for item in self.get_types() if item["id"] != type_id]
            self._write(self.types_path, types)
            examples = [item for item in self.get_examples() if item.get("category_id") != type_id]
            self._write(self.examples_path, examples)
            return types

    def get_examples(self) -> list[dict[str, Any]]:
        with self.lock:
            try:
                value = json.loads(self.examples_path.read_text(encoding="utf-8"))
                return value if isinstance(value, list) else []
            except (OSError, json.JSONDecodeError):
                return []

    def add_example(self, category_id: str, text: str, fields: dict[str, Any], source_name: str = "") -> dict[str, Any]:
        with self.lock:
            if category_id not in {item["id"] for item in self.get_types()}:
                raise ValueError("Type de document inconnu.")
            example = {
                "id": uuid.uuid4().hex,
                "category_id": category_id,
                "text": str(text)[:100_000],
                "fields": {str(key): str(value)[:500] for key, value in fields.items() if str(value).strip()},
                "source_name": str(source_name)[:200],
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
            examples = self.get_examples()
            examples.append(example)
            self._write(self.examples_path, examples)
            return example

    def delete_example(self, example_id: str) -> list[dict[str, Any]]:
        with self.lock:
            examples = [item for item in self.get_examples() if item.get("id") != example_id]
            self._write(self.examples_path, examples)
            return examples

    def clear_examples(self) -> None:
        with self.lock:
            self._write(self.examples_path, [])


def _tokens(text: str) -> set[str]:
    return {token for token in normalize(text).split() if len(token) > 1 and token not in STOP_WORDS}


def _cosine(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / ((len(left) * len(right)) ** 0.5)


def _keyword_in_text(term: str, normalized_text: str, document_words: set[str]) -> bool:
    """Exact phrase, or every significant word of a multi-word term present anywhere in the text."""
    key = normalize(term)
    if not key:
        return False
    if f" {key} " in normalized_text:
        return True
    words = [word for word in key.split() if len(word) > 1 and word not in STOP_WORDS]
    return len(words) >= 2 and all(word in document_words for word in words)


def classify(text: str, types: list[dict[str, Any]], examples: list[dict[str, Any]]) -> dict[str, Any]:
    normalized_text = f" {normalize(text)} "
    document_tokens = _tokens(text)
    document_words = set(normalized_text.split())
    results: list[dict[str, Any]] = []
    for doc_type in types:
        excludes = [normalize(term) for term in doc_type.get("exclude_keywords", []) if normalize(term)]
        excluded = any(f" {term} " in normalized_text for term in excludes)
        configured_keywords = list(doc_type.get("keywords", []))
        type_name = str(doc_type.get("name", ""))
        if normalize(type_name) and normalize(type_name) not in {normalize(term) for term in configured_keywords}:
            configured_keywords.append(type_name)
        keyword_matches = [term for term in configured_keywords if _keyword_in_text(term, normalized_text, document_words)]
        rule_score = min(0.95, 0.15 + 0.17 * len(keyword_matches)) if keyword_matches else 0.0
        example_scores = [
            _cosine(document_tokens, _tokens(item.get("text", "")))
            for item in examples if item.get("category_id") == doc_type["id"]
        ]
        learned_score = max(example_scores, default=0.0) * 0.88
        score = 0.0 if excluded else max(rule_score, learned_score)
        results.append({
            "id": doc_type["id"],
            "name": doc_type["name"],
            "confidence": round(score, 3),
            "keyword_matches": keyword_matches,
            "example_similarity": round(max(example_scores, default=0.0), 3),
        })
    results.sort(key=lambda result: result["confidence"], reverse=True)
    if not results:
        return {"category_id": None, "name": "À vérifier", "confidence": 0.0, "candidates": []}
    first = results[0]
    threshold = next((item.get("threshold", 0.28) for item in types if item["id"] == first["id"]), 0.28)
    accepted = first["confidence"] >= threshold
    return {
        "category_id": first["id"] if accepted else None,
        "name": first["name"] if accepted else "À vérifier",
        "confidence": first["confidence"],
        "candidates": results[:5],
    }


def _learned_aliases(category_id: str, field_id: str, examples: list[dict[str, Any]]) -> list[str]:
    counts: dict[str, int] = {}
    for example in examples:
        if example.get("category_id") != category_id:
            continue
        wanted = normalize(str(example.get("fields", {}).get(field_id, "")))
        if len(wanted) < 2:
            continue
        lines = str(example.get("text", "")).splitlines()
        for index, line in enumerate(lines):
            normalized_line, offsets = _normalize_with_offsets(line)
            value_match = re.search(r"(?<![a-z0-9])" + re.escape(wanted) + r"(?![a-z0-9])", normalized_line)
            if value_match:
                at = offsets[value_match.start()] if offsets else 0
                prefix = line[:at].strip(" \t:;,.|_-–—")
                if not prefix and index > 0:
                    previous = lines[index - 1].strip()
                    if len(previous) <= 70 and len(normalize(previous).split()) <= 8:
                        prefix = previous
                candidate = " ".join(prefix.split()[-5:]).strip(" :;,.|_-–—")
                if candidate and len(candidate) <= 60 and len(candidate.split()) <= 5:
                    counts[candidate] = counts.get(candidate, 0) + 1
                break
    return [alias for alias, _ in sorted(counts.items(), key=lambda pair: pair[1], reverse=True)[:10]]


def _normalise_value(value: str, mode: str) -> str:
    value = re.sub(r"\s+", " ", value).strip(" \t:;,.|_-–—")
    if mode == "uppercase":
        return value.upper()
    if mode == "digits":
        return "".join(char for char in value if char.isdigit())
    if mode == "date_iso":
        date = _extract_date(value)
        if date:
            for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y", "%Y-%m-%d"):
                try:
                    return datetime.strptime(date, fmt).date().isoformat()
                except ValueError:
                    pass
    return value


def _extract_date(value: str) -> str:
    match = DATE_RE.search(value)
    if match:
        return match.group(1)
    match = SPACED_DATE_RE.search(value)
    if match:
        return "/".join(match.groups())
    return ""


def _contains_alias(candidate: str, aliases: set[str]) -> bool:
    normalized = f" {normalize(candidate)} "
    return any(alias and f" {alias} " in normalized for alias in aliases)


def _label_value(text: str, aliases: list[str], is_date: bool, all_aliases: set[str]) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    prepared = [(line, *_normalize_with_offsets(line)) for line in lines]

    def is_label_continuation(candidate: str) -> bool:
        return _contains_alias(candidate, all_aliases)

    for alias in aliases:
        normalized_alias = normalize(alias)
        if not normalized_alias:
            continue
        for index, (line, normalized_line, offsets) in enumerate(prepared):
            label_match = re.search(r"(?<![a-z0-9])" + re.escape(normalized_alias) + r"(?![a-z0-9])", normalized_line)
            if not label_match:
                continue
            raw_end = offsets[label_match.end() - 1] + 1 if label_match.end() and offsets else 0
            suffix = line[min(len(line), raw_end):].strip(" \t:;,.|_-–—")
            if not is_date and "/" in line[min(len(line), raw_end):] and re.search(r"[A-Za-zÀ-ÿ]", suffix):
                # On bilingual IDs, text after a slash is often the translated label, not a value.
                suffix = ""
            candidates = [suffix]
            candidates.extend(lines[index + step] for step in range(1, 9) if index + step < len(lines))
            for candidate in candidates:
                if is_date:
                    date = _extract_date(candidate)
                    if date:
                        return date
                elif candidate and normalize(candidate) != normalized_alias:
                    # Do not mistake the next configured field label for this field's value.
                    if is_label_continuation(candidate):
                        continue
                    return candidate[:300]
    if is_date and not aliases:
        return _extract_date(text)
    return ""


CNI_OCR_ALIASES = {
    "nom": ["NOM", "SURNAME", "SUMAME", "NOM DE FAMILLE", "FAMILY NAME"],
    "prenoms": ["PRENOMS", "GIVEN NAMES"],
    "date_naissance": ["DATE DE NAISS", "DATE OF BIRTH", "NE(E) LE"],
    "lieu_naissance": ["LIEU DE NAISSANCE", "PLACE OF BIRTH"],
    "nationalite": ["NATIONALITE", "NATIONALITY"],
    "sexe": ["SEXE", "SEX"],
    "numero_document": ["N DU DOCUMENT", "NUMERO DU DOCUMENT", "DOCUMENT NO", "CARD NUMBER"],
    "date_expiration": ["DATE D'EXPIRATION", "DATE OF EXPIRY", "EXPIRY DATE", "EXPIRES"],
}


def _cni_field_value(field_id: str, text: str, aliases: list[str], all_aliases: set[str]) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    patterns = list(dict.fromkeys([*aliases, *CNI_OCR_ALIASES.get(field_id, [])]))
    label_indexes = [index for index, line in enumerate(lines) if _contains_alias(line, {normalize(alias) for alias in patterns})]
    if not label_indexes:
        return ""

    index = label_indexes[0]
    candidates = [
        line for line in lines[index + 1:index + 13]
        if not _contains_alias(line, all_aliases)
    ]
    if field_id in {"date_naissance", "date_expiration"}:
        return next((date for line in candidates if (date := _extract_date(line))), "")
    if field_id == "sexe":
        for line in candidates:
            match = re.search(r"(?<![A-Z])([MF])(?![A-Z])", line.upper())
            if match:
                return match.group(1)
        return ""
    if field_id == "nationalite":
        for line in candidates:
            match = re.search(r"(?<![A-Z])([A-Z]{3})(?![A-Z])", line.upper())
            if match:
                return match.group(1)
        return ""
    if field_id == "numero_document":
        for line in candidates:
            without_date = DATE_RE.sub(" ", line)
            without_date = SPACED_DATE_RE.sub(" ", without_date)
            compact = re.sub(r"[^A-Z0-9]", "", without_date.upper())
            if 6 <= len(compact) <= 16 and re.search(r"\d", compact):
                return compact
        return ""
    return candidates[0][:300] if candidates else ""


def _icao_check_digit(value: str) -> str | None:
    values = []
    for character in value:
        if character.isdigit():
            values.append(int(character))
        elif "A" <= character <= "Z":
            values.append(ord(character) - 55)
        elif character == "<":
            values.append(0)
        else:
            return None
    checksum = sum(number * weight for number, weight in zip(values, [7, 3, 1] * (len(values) // 3 + 1))) % 10
    return str(checksum)


def _mrz_date(value: str, expiration: bool = False) -> str:
    if not re.fullmatch(r"\d{6}", value):
        return ""
    year_short, month, day = int(value[:2]), int(value[2:4]), int(value[4:6])
    century = (1900 if year_short >= 80 else 2000) if expiration else (
        2000 if year_short <= datetime.now().year % 100 else 1900
    )
    try:
        return datetime(century + year_short, month, day).strftime("%d/%m/%Y")
    except ValueError:
        return ""


def _cni_mrz_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        candidate = re.sub(r"\s+", "", line.upper()).replace("«", "<").replace("‹", "<")
        if len(candidate) != 30 or candidate.count("<") < 5:
            continue
        if candidate[:6].isdigit() and candidate[6].isdigit() and _icao_check_digit(candidate[:6]) == candidate[6]:
            birth_date = _mrz_date(candidate[:6])
            if birth_date:
                values.setdefault("date_naissance", birth_date)
        if candidate[8:14].isdigit() and candidate[14].isdigit() and _icao_check_digit(candidate[8:14]) == candidate[14]:
            expiry_date = _mrz_date(candidate[8:14], expiration=True)
            if expiry_date:
                values.setdefault("date_expiration", expiry_date)
        if candidate[7] in {"M", "F"}:
            values.setdefault("sexe", candidate[7])
        if candidate[15:18].isalpha():
            values.setdefault("nationalite", candidate[15:18])
    return values


def extract_fields(text: str, doc_type: dict[str, Any], examples: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    all_aliases = {
        normalize(alias)
        for configured in doc_type.get("fields", [])
        for alias in configured.get("aliases", [])
        if normalize(alias)
    }
    if doc_type.get("id") == "carte-identite-fr":
        all_aliases.update(
            normalize(alias)
            for aliases in CNI_OCR_ALIASES.values()
            for alias in aliases
            if normalize(alias)
        )
    mrz_values = _cni_mrz_values(text) if doc_type.get("id") == "carte-identite-fr" else {}
    for field in doc_type.get("fields", []):
        strategy = field.get("strategy", "label")
        aliases = list(field.get("aliases", []))
        learned = _learned_aliases(doc_type["id"], field["id"], examples)
        aliases.extend(alias for alias in learned if normalize(alias) not in {normalize(item) for item in aliases})
        raw_value = ""
        used_mrz = False
        if doc_type.get("id") == "carte-identite-fr" and field["id"] in CNI_OCR_ALIASES:
            raw_value = _cni_field_value(field["id"], text, aliases, all_aliases)
            if not raw_value:
                raw_value = mrz_values.get(field["id"], "")
                used_mrz = bool(raw_value)
        elif strategy == "regex":
            try:
                match = re.search(field.get("pattern", ""), text, re.IGNORECASE | re.MULTILINE)
                if match:
                    raw_value = match.groupdict().get("value", "") or (match.group(1) if match.lastindex else match.group(0))
            except re.error:
                raw_value = ""
        elif strategy in {"label", "date"}:
            raw_value = _label_value(text, aliases, strategy == "date", all_aliases)
        value = _normalise_value(raw_value, field.get("normalizer", "trim"))
        result[field["id"]] = {
            "name": field["name"],
            "value": value,
            "required": bool(field.get("required", False)),
            "confidence": 0.82 if value and strategy == "regex" else (0.72 if value else 0.0),
            "source": "mrz_checksum" if value and used_mrz else ("rules" if value else ""),
            "learned_aliases": learned,
        }
    return result
