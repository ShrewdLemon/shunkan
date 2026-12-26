from shunkan.data.provider import (
    BrokerFirstProvider, SyntheticProvider, YFinanceProvider, history_source,
)


class _Kite:
    pass


def test_yahoo_history_is_labelled_yahoo():
    assert history_source(YFinanceProvider()) == "yahoo"


def test_broker_first_history_is_labelled_by_its_fallback_not_the_broker():
    p = BrokerFirstProvider(_Kite(), YFinanceProvider())
    assert p.broker_name == "_Kite"
    assert history_source(p) == "yahoo"


def test_synthetic_history_is_labelled_synthetic():
    assert history_source(SyntheticProvider()) == "synthetic"


def test_unknown_provider_is_not_guessed():
    assert history_source(object()) == "unknown"
