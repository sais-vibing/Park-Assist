"""Tests for the latest-frame buffer."""

import pytest

from app.camera_buffer import CameraBuffer


def test_empty_buffer_has_no_frame():
    assert CameraBuffer().latest("entrance") is None


def test_new_frame_overwrites_the_old_one():
    buf = CameraBuffer()
    buf.put("slots", b"old", at=1.0)
    buf.put("slots", b"new", at=2.0)
    assert buf.latest("slots") == (b"new", 2.0)


def test_roles_are_independent():
    buf = CameraBuffer()
    buf.put("entrance", b"in")
    buf.put("exit", b"out")
    assert buf.latest("entrance")[0] == b"in"
    assert buf.latest("exit")[0] == b"out"
    assert buf.latest("slots") is None


def test_unknown_role_is_rejected():
    with pytest.raises(ValueError):
        CameraBuffer().put("roof", b"x")
