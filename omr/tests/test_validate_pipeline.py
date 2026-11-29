from tools.validate_pipeline import _truth_state


def test_explicit_invalid_truth_state_is_supported():
    assert _truth_state({"marked": "A", "state": "invalid"}) == "invalid"
