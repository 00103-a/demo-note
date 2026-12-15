"""Stable error codes for local data operations."""


class DatabaseError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
