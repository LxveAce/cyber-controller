"""Handle JSON beyond the decoder's recursion limit as invalid input."""

from typing import Any

from flask.json.provider import DefaultJSONProvider


class NestedTooDeep(DefaultJSONProvider):
    def loads(self, s: str | bytes, **kwargs) -> Any:
        try:
            return super().loads(s, **kwargs)
        except RecursionError as error:
            raise ValueError("JSON is nested too deeply") from error
