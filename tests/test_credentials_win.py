"""Tests for Windows Credential Manager helper (uses throwaway test entry)."""

from __future__ import annotations

import sys
import uuid

import pytest

from freefall import credentials_win


def test_target_name_validation():
    assert credentials_win._target_name("GEMINI_API_KEY") == "Freefall/GEMINI_API_KEY"
    assert credentials_win._target_name("Freefall/CUSTOM") == "Freefall/CUSTOM"
    with pytest.raises(ValueError):
        credentials_win._target_name("")
    with pytest.raises(ValueError):
        credentials_win._target_name("bad\nname")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager only")
def test_round_trip_and_cleanup():
    name = f"test-{uuid.uuid4().hex}"
    try:
        assert credentials_win.get_secret(name) is None
        assert credentials_win.has_secret(name) is False

        credentials_win.set_secret(name, "throwaway-test-value-not-a-real-key")
        assert credentials_win.has_secret(name) is True
        assert credentials_win.get_secret(name) == "throwaway-test-value-not-a-real-key"

        assert credentials_win.delete_secret(name) is True
        assert credentials_win.delete_secret(name) is False
        assert credentials_win.get_secret(name) is None
    finally:
        credentials_win.delete_secret(name)
