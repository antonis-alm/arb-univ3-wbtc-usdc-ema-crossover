import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from almanak.framework.teardown import TeardownMode
from strategy import ArbUniv3WbtcUsdcEmaCrossoverStrategy


def _intent_type(intent) -> str:
    return getattr(getattr(intent, "intent_type", None), "value", "")


def _balance(symbol: str, amount: str, amount_usd: str):
    return SimpleNamespace(
        symbol=symbol,
        balance=Decimal(amount),
        balance_usd=Decimal(amount_usd),
        address="",
    )


def _ma(value: str):
    return SimpleNamespace(value=Decimal(value))


@pytest.fixture
def config() -> dict:
    with open(Path(__file__).parent.parent / "config.json") as f:
        return json.load(f)


@pytest.fixture
def strategy(config: dict) -> ArbUniv3WbtcUsdcEmaCrossoverStrategy:
    return ArbUniv3WbtcUsdcEmaCrossoverStrategy(
        config=config,
        chain="arbitrum",
        wallet_address="0x" + "1" * 40,
    )


def _market(quote_usd: str = "1000", base_usd: str = "1000") -> MagicMock:
    market = MagicMock()
    market.chain = "arbitrum"

    quote = _balance("USDC", "1000", quote_usd)
    base = _balance("WBTC", "1", base_usd)

    def _balance_side_effect(token: str):
        if token == "USDC":
            return quote
        if token == "WBTC":
            return base
        raise ValueError("unknown token")

    market.balance.side_effect = _balance_side_effect
    return market


def test_min_trade_usd_must_be_exactly_one(config: dict):
    bad = dict(config)
    bad["min_trade_usd"] = "2"
    with pytest.raises(ValueError, match="min_trade_usd must be exactly 1"):
        ArbUniv3WbtcUsdcEmaCrossoverStrategy(
            config=bad,
            chain="arbitrum",
            wallet_address="0x" + "1" * 40,
        )


def test_warmup_holds_and_seeds_previous_spread(strategy):
    market = _market()
    market.ema.side_effect = [_ma("101"), _ma("100")]

    intent = strategy.decide(market)

    assert _intent_type(intent) == "HOLD"
    assert strategy._prev_ema_spread == Decimal("1")


def test_bullish_cross_buys(strategy):
    strategy._prev_ema_spread = Decimal("-1")
    market = _market(quote_usd="1000")
    market.ema.side_effect = [_ma("105"), _ma("100")]

    intent = strategy.decide(market)

    assert _intent_type(intent) == "SWAP"
    assert intent.from_token == "USDC"
    assert intent.to_token == "WBTC"
    assert intent.amount_usd == Decimal("25")


def test_bearish_cross_sells(strategy):
    strategy._prev_ema_spread = Decimal("1")
    market = _market(base_usd="1000")
    market.ema.side_effect = [_ma("95"), _ma("100")]

    intent = strategy.decide(market)

    assert _intent_type(intent) == "SWAP"
    assert intent.from_token == "WBTC"
    assert intent.to_token == "USDC"
    assert intent.amount_usd == Decimal("25")


def test_no_cross_holds(strategy):
    strategy._prev_ema_spread = Decimal("2")
    market = _market()
    market.ema.side_effect = [_ma("103"), _ma("100")]

    intent = strategy.decide(market)

    assert _intent_type(intent) == "HOLD"


def test_bull_cross_with_insufficient_quote_holds(strategy):
    strategy._prev_ema_spread = Decimal("-1")
    market = _market(quote_usd="10")
    market.ema.side_effect = [_ma("105"), _ma("100")]

    intent = strategy.decide(market)

    assert _intent_type(intent) == "HOLD"


def test_bear_cross_with_insufficient_base_holds(strategy):
    strategy._prev_ema_spread = Decimal("1")
    market = _market(base_usd="10")
    market.ema.side_effect = [_ma("95"), _ma("100")]

    intent = strategy.decide(market)

    assert _intent_type(intent) == "HOLD"


def test_ema_unavailable_returns_hold(strategy):
    market = _market()
    market.ema.side_effect = ValueError("ema unavailable")

    intent = strategy.decide(market)

    assert _intent_type(intent) == "HOLD"
    assert "Data unavailable" in intent.reason


@pytest.mark.parametrize(
    "force_action,expected_from,expected_to,expected_amount",
    [
        ("buy", "USDC", "WBTC", Decimal("25")),
        ("sell", "WBTC", "USDC", Decimal("25")),
    ],
)
def test_force_action_buy_sell(config, force_action, expected_from, expected_to, expected_amount):
    cfg = dict(config)
    cfg["force_action"] = force_action
    s = ArbUniv3WbtcUsdcEmaCrossoverStrategy(
        config=cfg,
        chain="arbitrum",
        wallet_address="0x" + "1" * 40,
    )

    intent = s.decide(_market())

    assert _intent_type(intent) == "SWAP"
    assert intent.from_token == expected_from
    assert intent.to_token == expected_to
    assert intent.amount_usd == expected_amount


def test_force_action_close_all(config):
    cfg = dict(config)
    cfg["force_action"] = "close_all"
    s = ArbUniv3WbtcUsdcEmaCrossoverStrategy(
        config=cfg,
        chain="arbitrum",
        wallet_address="0x" + "1" * 40,
    )

    intent = s.decide(_market())

    assert _intent_type(intent) == "SWAP"
    assert intent.from_token == "WBTC"
    assert intent.to_token == "USDC"
    assert intent.amount == "all"


def test_teardown_generates_all_swap_when_holding(strategy):
    strategy._holding_base = True

    intents = strategy.generate_teardown_intents(mode=TeardownMode.SOFT)

    assert len(intents) == 1
    assert _intent_type(intents[0]) == "SWAP"
    assert intents[0].amount == "all"


def test_hard_teardown_slippage_is_wider(strategy):
    strategy._holding_base = True

    soft = strategy.generate_teardown_intents(mode=TeardownMode.SOFT)
    hard = strategy.generate_teardown_intents(mode=TeardownMode.HARD)

    assert hard[0].max_slippage >= soft[0].max_slippage


def test_state_persistence_round_trip(config):
    s1 = ArbUniv3WbtcUsdcEmaCrossoverStrategy(
        config=config,
        chain="arbitrum",
        wallet_address="0x" + "1" * 40,
    )
    s1._prev_ema_spread = Decimal("3.5")
    s1._holding_base = True
    s1._last_signal = "bullish_cross"

    saved = s1.get_persistent_state()

    s2 = ArbUniv3WbtcUsdcEmaCrossoverStrategy(
        config=config,
        chain="arbitrum",
        wallet_address="0x" + "1" * 40,
    )
    s2.load_persistent_state(saved)

    assert s2._prev_ema_spread == Decimal("3.5")
    assert s2._holding_base is True
    assert s2._last_signal == "bullish_cross"
