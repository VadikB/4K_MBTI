import pytest

from scripts import student_pilot_test_bundle


def test_unapproved_timing_change_is_refused_before_source_loading(tmp_path, monkeypatch):
    original = student_pilot_test_bundle.TEST_MANIFEST.read_bytes()
    assert b'"calendar_window_seconds": 259200' in original
    modified = tmp_path / "manifest.json"
    modified.write_bytes(original.replace(b'259200', b'172800'))
    monkeypatch.setattr(student_pilot_test_bundle, "TEST_MANIFEST", modified)

    def unexpected_source_load(*args, **kwargs):
        pytest.fail("Changed approval must stop before resolving the accepted sources")

    monkeypatch.setattr(student_pilot_test_bundle, "release_inputs", unexpected_source_load)
    with pytest.raises(ValueError, match="^STUDENT_RELEASE_TEST_APPROVAL_CHECKSUM_MISMATCH$"):
        student_pilot_test_bundle.load_test_release()
