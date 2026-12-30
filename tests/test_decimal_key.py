"""decimal_key: one spelling per number, and never an exception for a bad id."""

import pytest

from betfair_results_downloader.csv_utils import decimal_key


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("1.251500100", "1.2515001"),  # trailing zeros are one market
        ("1.2515001", "1.2515001"),
        ("123.0", "123"),  # a betId that went through a float
        ("100", "100"),  # never scientific notation
        (" 42 ", "42"),
    ],
)
def test_equal_numbers_share_one_key(raw: str, key: str) -> None:
    assert decimal_key(raw) == key


@pytest.mark.parametrize("raw", ["", "abc", "nan", "NaN"])
def test_an_id_that_is_not_a_number_is_returned_as_written(raw: str) -> None:
    assert decimal_key(raw) == raw


@pytest.mark.parametrize("raw", ["inf", "-Infinity"])
def test_an_infinite_id_is_a_key_not_a_crash(raw: str) -> None:
    # Decimal reports an infinity's exponent as the letter "F"; comparing
    # that with zero used to raise TypeError in the middle of a step.
    assert decimal_key(raw) in {"Infinity", "-Infinity"}
