"""Errors the user can act on, translated at the HTTP boundary.

The converters stay independent from the web layer: they raise ``UserError``
with a translation key (``static/i18n/*.json``) and its parameters. ``str()``
keeps the Italian text, so logs and command-line callers remain readable.
"""
from __future__ import annotations


class UserError(ValueError):
    def __init__(self, key: str, message: str, **params: object):
        super().__init__(message)
        self.key = key
        self.params = params
