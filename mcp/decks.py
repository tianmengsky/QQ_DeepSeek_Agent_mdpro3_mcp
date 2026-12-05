"""Local YDK catalogue and strict validation against the client's read-only card DB."""
from __future__ import annotations

from contextlib import closing
import re
import sqlite3
from pathlib import Path, PureWindowsPath

EXTRA_MASK = 0x40 | 0x2000 | 0x800000 | 0x4000000
MAX_YDK_BYTES = 128 * 1024
RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)


class DeckError(ValueError):
    pass


def safe_filename(name: str) -> str:
    if not name or len(name) > 100 or name != name.strip() or name.endswith((".", " ")):
        raise DeckError("invalid_deck_name")
    if any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name) or RESERVED.match(name) or PureWindowsPath(name).is_reserved():
        raise DeckError("invalid_deck_name")
    stem = name[:-4] if name.lower().endswith(".ydk") else name
    if stem in ("", ".", "..") or stem.endswith((".", " ")):
        raise DeckError("invalid_deck_name")
    return stem + ".ydk"


class DeckStore:
    def __init__(self, roots: dict[str, Path], import_root: Path, database: Path):
        self.roots = {alias: Path(root).resolve() for alias, root in roots.items()}
        self.import_root = Path(import_root).resolve()
        self.database = Path(database).resolve()

    def card_types(self) -> dict[int, int]:
        # mode=ro makes a missing DB an error instead of creating an empty one.
        try:
            with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as connection:
                return dict(connection.execute("SELECT id,type FROM datas"))
        except sqlite3.Error as exc:
            raise DeckError("card_database_unavailable") from exc

    def validate(self, text: str) -> dict:
        errors: list[str] = []
        sections: dict[str, list[int]] = {"main": [], "extra": [], "side": []}
        if len(text.encode("utf-8")) > MAX_YDK_BYTES:
            return {"valid": False, "errors": ["deck_too_large"], "counts": {k: 0 for k in sections}}
        section = None
        markers = []
        for line_number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
            line = raw.strip()
            if not line:
                continue
            marker = {"#main": "main", "#extra": "extra", "!side": "side"}.get(line.lower())
            if marker:
                markers.append(marker)
                section = marker
                continue
            if line.startswith("#"):
                continue  # Standard YDK creator/comment lines.
            if section is None or not re.fullmatch(r"[0-9]+", line) or int(line) <= 0 or int(line) > 2147483647:
                errors.append(f"line_{line_number}:invalid_card_or_section")
                continue
            sections[section].append(int(line))
        if markers != ["main", "extra", "side"]:
            errors.append("expected_order:#main,#extra,!side")
        counts = {key: len(cards) for key, cards in sections.items()}
        if not 40 <= counts["main"] <= 60:
            errors.append("main_count_must_be_40_to_60")
        if counts["extra"] > 15:
            errors.append("extra_count_exceeds_15")
        if counts["side"] > 15:
            errors.append("side_count_exceeds_15")
        try:
            types = self.card_types()
        except DeckError as exc:
            errors.append(str(exc))
            types = None
        if types is not None:
            for key, cards in sections.items():
                for card in sorted(set(cards)):
                    if card not in types:
                        errors.append(f"unknown_card:{card}")
                    elif key == "main" and types[card] & EXTRA_MASK:
                        errors.append(f"extra_card_in_main:{card}")
                    elif key == "extra" and not types[card] & EXTRA_MASK:
                        errors.append(f"non_extra_card_in_extra:{card}")
        return {"valid": not errors, "errors": errors, "counts": counts}

    def _paths(self) -> dict[str, Path]:
        found = {}
        for alias, root in sorted(self.roots.items()):
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*.ydk"), key=lambda p: p.as_posix().casefold()):
                resolved = path.resolve()
                if path.is_symlink() or not resolved.is_relative_to(root) or not path.is_file():
                    continue
                found[f"{alias}/{path.relative_to(root).as_posix()}"] = resolved
        return found

    def read(self, path: Path) -> str:
        if path.stat().st_size > MAX_YDK_BYTES:
            raise DeckError("deck_too_large")
        try:
            return path.read_text(encoding="utf-8-sig")
        except UnicodeError as exc:
            raise DeckError("deck_must_be_utf8") from exc

    def list(self) -> dict:
        result = []
        for deck_id, path in self._paths().items():
            try:
                validation = self.validate(self.read(path))
            except (DeckError, OSError) as exc:
                validation = {"valid": False, "errors": [str(exc) if isinstance(exc, DeckError) else "deck_read_failed"], "counts": {}}
            result.append({"deck_id": deck_id, "name": path.stem, "validation": validation})
        return {"decks": result, "card_database": str(self.database), "banlist_checked": False}

    def selected(self, deck_id: str) -> tuple[Path, str, dict]:
        path = self._paths().get(deck_id)
        if path is None:
            raise DeckError("unknown_deck_id")
        text = self.read(path)
        validation = self.validate(text)
        if not validation["valid"]:
            raise DeckError("invalid_deck:" + ",".join(validation["errors"]))
        return path, text, validation

    def add(self, name: str, path: str | None = None, ydk_text: str | None = None) -> dict:
        filename = safe_filename(name)
        if (path is None) == (ydk_text is None):
            raise DeckError("provide_exactly_one_of_path_or_ydk_text")
        if path is not None:
            source = Path(path)
            if not source.is_absolute() or source.suffix.lower() != ".ydk" or not source.is_file():
                raise DeckError("source_must_be_absolute_ydk_file")
            text = self.read(source)
        else:
            text = ydk_text
        validation = self.validate(text)
        if not validation["valid"]:
            return {"ok": False, "error": "invalid_deck", "validation": validation}
        self.import_root.mkdir(parents=True, exist_ok=True)
        target = self.import_root / filename
        # Explicit case-insensitive check also protects imports on non-Windows test hosts.
        if any(item.name.casefold() == filename.casefold() for item in self.import_root.iterdir()):
            raise DeckError("deck_already_exists")
        try:
            with target.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(text.lstrip("\ufeff"))
        except FileExistsError as exc:
            raise DeckError("deck_already_exists") from exc
        alias = next((key for key, root in self.roots.items() if root == self.import_root), None)
        if alias is None:
            raise DeckError("import_catalogue_not_configured")
        return {"ok": True, "deck_id": f"{alias}/{filename}", "validation": validation}
