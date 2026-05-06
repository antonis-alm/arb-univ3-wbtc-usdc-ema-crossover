"""Arbitrum Uniswap V3 WBTC/USDC EMA crossover strategy."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Optional

from almanak.framework.intents import Intent
from almanak.framework.strategies import IntentStrategy, MarketSnapshot, almanak_strategy
from almanak.framework.teardown import (
    PositionInfo,
    PositionType,
    TeardownMode,
    TeardownPositionSummary,
)


@almanak_strategy(
    name="arb_univ3_wbtc_usdc_ema_crossover",
    description="EMA(5/10) momentum crossover using Uniswap V3 spot swaps on Arbitrum",
    version="1.0.0",
    author="Generated",
    tags=["ema", "crossover", "uniswap_v3", "arbitrum", "wbtc", "usdc"],
    supported_chains=["arbitrum"],
    supported_protocols=["uniswap_v3"],
    intent_types=["SWAP", "HOLD"],
    default_chain="arbitrum",
)
class ArbUniv3WbtcUsdcEmaCrossoverStrategy(IntentStrategy):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.protocol = str(self._cfg("protocol", "uniswap_v3"))
        self.base_token = str(self._cfg("base_token", "WBTC"))
        self.quote_token = str(self._cfg("quote_token", "USDC"))
        self.ema_fast_period = int(self._cfg("ema_fast_period", 5))
        self.ema_slow_period = int(self._cfg("ema_slow_period", 10))
        self.timeframe = str(self._cfg("timeframe", "5m"))
        self.trade_size_usd = Decimal(str(self._cfg("trade_size_usd", "25")))
        self.min_trade_usd = Decimal(str(self._cfg("min_trade_usd", "1")))
        self.max_slippage = Decimal(str(self._cfg("max_slippage", "0.005")))
        self.force_action = str(self._cfg("force_action", "")).strip().lower()

        if self.min_trade_usd != Decimal("1"):
            raise ValueError("min_trade_usd must be exactly 1")

        self._prev_ema_spread: Decimal | None = None
        self._holding_base = False
        self._last_signal = ""

    def _cfg(self, key: str, default: Any) -> Any:
        if isinstance(self.config, dict):
            return self.config.get(key, default)
        return getattr(self.config, key, default)

    def decide(self, market: MarketSnapshot) -> Optional[Intent]:
        if self.force_action:
            return self._forced_intent()

        try:
            quote_balance = market.balance(self.quote_token)
            base_balance = market.balance(self.base_token)
            ema_fast = market.ema(
                self.base_token,
                period=self.ema_fast_period,
                timeframe=self.timeframe,
            ).value
            ema_slow = market.ema(
                self.base_token,
                period=self.ema_slow_period,
                timeframe=self.timeframe,
            ).value
        except ValueError as exc:
            return Intent.hold(reason=f"Data unavailable: {exc}")

        spread = Decimal(str(ema_fast)) - Decimal(str(ema_slow))

        if self._prev_ema_spread is None:
            self._prev_ema_spread = spread
            self._last_signal = "warmup"
            return Intent.hold(reason="Warmup: waiting for previous EMA spread")

        bullish_cross = self._prev_ema_spread <= Decimal("0") and spread > Decimal("0")
        bearish_cross = self._prev_ema_spread >= Decimal("0") and spread < Decimal("0")
        self._prev_ema_spread = spread

        if self.trade_size_usd < self.min_trade_usd:
            return Intent.hold(
                reason=f"trade_size_usd {self.trade_size_usd} is below min_trade_usd {self.min_trade_usd}"
            )

        if bullish_cross:
            if quote_balance.balance_usd < self.trade_size_usd:
                self._last_signal = "bullish_insufficient_quote"
                return Intent.hold(reason="Insufficient quote balance for buy")
            self._last_signal = "bullish_cross"
            return Intent.swap(
                from_token=self.quote_token,
                to_token=self.base_token,
                amount_usd=self.trade_size_usd,
                max_slippage=self.max_slippage,
                protocol=self.protocol,
                chain=self.chain,
            )

        if bearish_cross:
            if base_balance.balance_usd < self.trade_size_usd:
                self._last_signal = "bearish_insufficient_base"
                return Intent.hold(reason="Insufficient base balance for sell")
            self._last_signal = "bearish_cross"
            return Intent.swap(
                from_token=self.base_token,
                to_token=self.quote_token,
                amount_usd=self.trade_size_usd,
                max_slippage=self.max_slippage,
                protocol=self.protocol,
                chain=self.chain,
            )

        self._last_signal = "no_cross"
        return Intent.hold(reason="No EMA crossover")

    def _forced_intent(self) -> Intent:
        if self.force_action == "buy":
            return Intent.swap(
                from_token=self.quote_token,
                to_token=self.base_token,
                amount_usd=self.trade_size_usd,
                max_slippage=self.max_slippage,
                protocol=self.protocol,
                chain=self.chain,
            )

        if self.force_action == "sell":
            return Intent.swap(
                from_token=self.base_token,
                to_token=self.quote_token,
                amount_usd=self.trade_size_usd,
                max_slippage=self.max_slippage,
                protocol=self.protocol,
                chain=self.chain,
            )

        if self.force_action == "close_all":
            return Intent.swap(
                from_token=self.base_token,
                to_token=self.quote_token,
                amount="all",
                max_slippage=self.max_slippage,
                protocol=self.protocol,
                chain=self.chain,
            )

        return Intent.hold(reason=f"Unknown force_action: {self.force_action}")

    def on_intent_executed(self, intent, success: bool, result):
        if not success:
            return

        intent_type = getattr(intent, "intent_type", None)
        if not intent_type or getattr(intent_type, "value", "") != "SWAP":
            return

        from_token = getattr(intent, "from_token", None)
        to_token = getattr(intent, "to_token", None)

        if to_token == self.base_token and from_token == self.quote_token:
            self._holding_base = True
        elif from_token == self.base_token and to_token == self.quote_token:
            self._holding_base = False

    def get_persistent_state(self):
        return {
            "prev_ema_spread": str(self._prev_ema_spread) if self._prev_ema_spread is not None else None,
            "holding_base": self._holding_base,
            "last_signal": self._last_signal,
        }

    def load_persistent_state(self, state):
        if not state:
            return

        raw_spread = state.get("prev_ema_spread")
        self._prev_ema_spread = Decimal(str(raw_spread)) if raw_spread is not None else None
        self._holding_base = bool(state.get("holding_base", False))
        self._last_signal = str(state.get("last_signal", ""))

    def get_open_positions(self):
        positions = []
        if self._holding_base:
            positions.append(
                PositionInfo(
                    position_type=PositionType.TOKEN,
                    position_id="arb_univ3_wbtc_usdc_ema_crossover_wbtc",
                    chain=self.chain,
                    protocol=self.protocol,
                    value_usd=Decimal("0"),
                    details={"asset": self.base_token, "quote": self.quote_token},
                )
            )

        return TeardownPositionSummary(
            strategy_id=getattr(self, "strategy_id", self.STRATEGY_NAME),
            timestamp=datetime.now(UTC),
            positions=positions,
        )

    def generate_teardown_intents(self, mode: TeardownMode, market: MarketSnapshot | None = None) -> list[Intent]:
        if not self._holding_base:
            return []

        slippage = Decimal("0.03") if mode == TeardownMode.HARD else self.max_slippage
        return [
            Intent.swap(
                from_token=self.base_token,
                to_token=self.quote_token,
                amount="all",
                max_slippage=slippage,
                protocol=self.protocol,
                chain=self.chain,
            )
        ]

    def get_status(self) -> dict[str, Any]:
        return {
            "strategy": self.STRATEGY_NAME,
            "chain": self.chain,
            "base_token": self.base_token,
            "quote_token": self.quote_token,
            "timeframe": self.timeframe,
            "ema_fast_period": self.ema_fast_period,
            "ema_slow_period": self.ema_slow_period,
            "trade_size_usd": str(self.trade_size_usd),
            "min_trade_usd": str(self.min_trade_usd),
            "force_action": self.force_action,
            "holding_base": self._holding_base,
            "last_signal": self._last_signal,
            "prev_ema_spread": str(self._prev_ema_spread) if self._prev_ema_spread is not None else None,
        }
