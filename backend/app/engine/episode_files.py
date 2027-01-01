"""Conservative file lookup shared by read-only audits and task reconciliation."""
from collections import Counter, defaultdict
from pathlib import Path
import unicodedata


def _key(name):
    # BOM, zero-width format controls and decomposed accents can differ across devices.
    return unicodedata.normalize("NFC", "".join(c for c in name if unicodedata.category(c) != "Cf"))


def valid_name(name):
    return (isinstance(name, str) and name not in ("", ".", "..")
            and not any(c in name for c in ("/", "\\", "\x00")))


class EpisodeFiles:
    def __init__(self, directory: Path, rows):
        self.directory = directory
        self.claims = Counter(_key(row["file"]) for row in rows
                              if isinstance(row, dict) and valid_name(row.get("file")))
        self.candidates = None

    def lookup(self, name, recorded_size, minimum=4096):
        """Return (path, reason). Never infer a match from just a chapter number."""
        if not valid_name(name):
            return None, "invalid_path"
        exact = self.directory / name
        if exact.is_symlink():
            return None, "symlink"
        if exact.is_file():
            return exact, "exact"
        if self.candidates is None:
            self.candidates = defaultdict(list)
            for path in self.directory.iterdir():
                if not path.is_symlink() and path.is_file():
                    self.candidates[_key(path.name)].append(path)
        key = _key(name)
        candidates = self.candidates.get(key, [])
        if not candidates:
            return None, "missing"
        if len(candidates) != 1 or self.claims[key] != 1:
            return None, "ambiguous"
        path = candidates[0]
        if path.is_symlink() or not path.is_file() or recorded_size <= minimum or path.stat().st_size != recorded_size:
            return None, "unconfirmed"
        return path, "normalized"
