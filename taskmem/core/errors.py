"""Error codes of the TaskMem contract (Design.md §9.3)."""
from __future__ import annotations

EXIT_CODES = {
    "E_SCHEMA": 2, "E_INVARIANT": 2, "E_STATE": 2, "E_SCOPE": 2, "E_CYCLE": 2,
    "E_SUMMARY": 2, "E_NEED_BRANCH": 2, "E_CAP": 2,
    "E_NOT_FOUND": 3, "E_CONFLICT": 4, "E_LOCKED": 5,
    "E_DOTPM_DOWN": 6,  # retired with the dotpm Local API: kept in the contract, raised only by the B4 migration
    "E_CONTRACT_VERSION": 7,
    "E_INTERNAL": 8,   # an unexpected exception (a bug); the message names its type
    "E_BACKUP": 9,     # a backup archive failed verification (corrupt, incomplete or not restorable)
}


class TmError(Exception):
    """A contract error. `code` is one of EXIT_CODES; `data` carries extras (e.g. candidates)."""

    def __init__(self, code: str, message: str, **data):
        if code not in EXIT_CODES:
            raise ValueError(f"unknown error code {code}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.code]

    def to_dict(self) -> dict:
        out = {"code": self.code, "message": self.message}
        if self.data:
            out["data"] = self.data
        return out
