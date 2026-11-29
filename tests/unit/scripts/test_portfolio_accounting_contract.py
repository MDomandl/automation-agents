"""M1.80 model accounting contract with supplied, synthetic close prices."""

import importlib
from datetime import date, datetime, time, timedelta, timezone

import pytest


FIRST = date(2025, 6, 27)
SECOND = date(2025, 6, 30)
THIRD = date(2025, 7, 1)
FOURTH = date(2025, 7, 2)


@pytest.fixture
def model(m1_isolation):
    return importlib.import_module("aktien_oop.portfolio_accounting")


def observed(session):
    return datetime.combine(session + timedelta(days=1), time(12), timezone.utc)


def test_hold_values_constant_quantities_and_drifting_weights(model):
    state = model.PortfolioState(FIRST, "USD", 0, {"AAA": 0.5, "BBB": 0.5})
    costs = model.ModelCosts(10, 5)
    start = model.value_at_close(state, model.ModelClose(FIRST, "USD", {"AAA": 1, "BBB": 1}), observed(FIRST), costs)
    hold = model.book_rebalance(state, model.RebalancePlan(FIRST, "HOLD"),
                                model.ModelClose(SECOND, "USD", {"AAA": 1.1, "BBB": 1}), observed(SECOND), costs)
    end = model.value_at_close(hold.state, model.ModelClose(THIRD, "USD", {"AAA": 1.1, "BBB": 1.1}),
                               observed(THIRD), costs)
    assert [start.nav, hold.after.nav, end.nav] == pytest.approx([1, 1.05, 1.10])
    assert hold.state.quantities == state.quantities
    assert hold.after.weights == pytest.approx({"AAA": 0.55 / 1.05, "BBB": 0.50 / 1.05, "CASH": 0})
    assert hold.quantity_changes == {}
    assert hold.turnover == hold.fees == hold.slippage == 0


@pytest.mark.parametrize(("fee", "slip", "cost"), [(0, 0, 0), (0, 5, 5), (10, 5, 15)])
def test_fully_invested_target_is_financed_at_net_nav(model, fee, slip, cost):
    start = model.PortfolioState(FIRST, "USD", 10_000, {})
    plan = model.RebalancePlan(FIRST, "PROCEED", {"AAA": 1})
    booking = model.book_rebalance(start, plan, model.ModelClose(SECOND, "USD", {"AAA": 10}),
                                   observed(SECOND), model.ModelCosts(fee, slip))
    assert booking.before.weights == {"CASH": 1}
    assert booking.turnover == 1
    assert (booking.fees, booking.slippage) == pytest.approx((fee, slip))
    assert booking.after.nav == booking.purchases == pytest.approx(10_000 - cost)
    assert booking.state.quantities["AAA"] == pytest.approx((10_000 - cost) / 10)
    assert booking.state.cash == booking.sales == 0
    assert start.cash == 10_000 and not start.quantities


def test_partial_sale_new_purchase_liquidation_and_reentry(model):
    costs = model.ModelCosts(20, 10)
    state = model.PortfolioState(FIRST, "USD", 40, {"AAA": 6})
    target = model.RebalancePlan(FIRST, "PROCEED", {"AAA": 0.2, "BBB": 0.5, "CASH": 0.3})
    prices = {"AAA": 10, "BBB": 25}
    order = model.book_rebalance(state, target, model.ModelClose(SECOND, "USD", prices), observed(SECOND), costs)
    assert order.before.nav == 100
    assert order.turnover == pytest.approx(0.5)
    assert (order.fees, order.slippage) == pytest.approx((0.10, 0.05))
    assert order.quantity_changes == pytest.approx({"AAA": -4.003, "BBB": 1.997})
    assert (order.sales, order.purchases, order.state.cash) == pytest.approx((40.03, 49.925, 29.955))
    assert order.after.nav == pytest.approx(99.85)
    assert order.after.weights == pytest.approx(target.target_weights)
    sell = model.book_rebalance(order.state, model.RebalancePlan(SECOND, "SELL"),
                                model.ModelClose(THIRD, "USD", prices), observed(THIRD), costs)
    assert not sell.state.quantities
    assert sell.sales == pytest.approx(0.7 * 99.85)
    assert sell.state.cash == sell.after.nav == pytest.approx(99.85 * (1 - 0.7 * 0.003))
    buy = model.book_rebalance(sell.state, model.RebalancePlan(THIRD, "PROCEED", {"BBB": 1}),
                               model.ModelClose(FOURTH, "USD", prices), observed(FOURTH), costs)
    assert buy.turnover == 1
    assert buy.state.cash == 0
    assert buy.after.nav == pytest.approx(sell.after.nav * (1 - 0.003))


def test_cash_yield_compounds_only_actual_cash_on_sessions(model):
    state = model.PortfolioState(FIRST, "USD", 100, {"AAA": 1})
    costs = model.ModelCosts(0, 0, cash_yield_annual=0.1)
    close = model.ModelClose(THIRD, "USD", {"AAA": 50})
    value = model.value_at_close(state, close, observed(THIRD), costs)
    assert value.cash == pytest.approx(100 * 1.1 ** (2 / 252))
    assert value.nav == pytest.approx(50 + value.cash)
    assert state.cash == 100


def test_pending_at_holiday_weekend_then_replay_of_same_event(model):
    signal = date(2025, 7, 3)
    execution = date(2025, 7, 7)
    state = model.PortfolioState(signal, "USD", 100, {})
    plan = model.RebalancePlan(signal, "PROCEED", {"AAA": 1})
    costs = model.ModelCosts(0, 5)
    assert plan.event_id == (signal, execution)
    close = model.ModelClose(execution, "USD", {"AAA": 1})
    # After the scheduled NYSE close, before local midnight and finality.
    incomplete = datetime(2025, 7, 7, 21, tzinfo=timezone.utc)
    assert model.book_rebalance(state, plan, close, incomplete, costs) is None
    with pytest.raises(model.DataQualityError, match="MODEL_CLOSE_NOT_AVAILABLE"):
        model.value_at_close(state, close, incomplete, costs)
    booking = model.book_rebalance(state, plan, close, observed(execution), costs)
    assert booking.slippage == pytest.approx(0.05)
    assert state.cash == 100 and not state.quantities
    same_event = model.RebalancePlan(signal, "PROCEED", {"AAA": 1})
    assert same_event.event_id == plan.event_id
    with pytest.raises(model.DataQualityError, match="MODEL_EVENT_ALREADY_PASSED"):
        model.book_rebalance(booking.state, same_event, close, observed(execution), costs)
    assert booking.state.quantities["AAA"] == pytest.approx(99.95)


@pytest.mark.parametrize(("new_weight", "expected"), [(0.3125, 0.25), (0.375, 0.375)])
def test_friction_uses_signal_valuation_and_target_stays_fixed(model, new_weight, expected):
    core = importlib.import_module("aktien_oop.core_calc")
    state = model.PortfolioState(FIRST, "USD", 0, {"AAA": 1, "BBB": 1})
    costs = model.ModelCosts(0, 0)
    signal = model.value_at_close(state, model.ModelClose(FIRST, "USD", {"AAA": 1, "BBB": 3}),
                                  observed(FIRST), costs)
    params = core.CalcParams(as_of=str(FIRST), period="100d", score_days=63, vol_days=10,
                             adjusted=False, friction_eps=0.125)
    candidate = {"AAA": new_weight, "BBB": 1 - new_weight}
    target = core._apply_friction_eps(candidate, dict(signal.weights), params)
    plan = model.RebalancePlan(FIRST, "PROCEED", target)
    target["AAA"] = 1
    assert plan.target_weights["AAA"] == expected
    booking = model.book_rebalance(state, plan, model.ModelClose(SECOND, "USD", {"AAA": 3, "BBB": 3}),
                                   observed(SECOND), costs)
    assert booking.before.weights["AAA"] == 0.5
    assert booking.turnover == pytest.approx(abs(expected - 0.5))
    assert booking.after.weights["AAA"] == pytest.approx(expected)


@pytest.mark.parametrize(("action", "target", "prices"), [
    ("HOLD", {}, {}),
    ("SELL", {}, {}),
    ("PROCEED", {"BBB": 1}, {"AAA": 10}),
])
def test_missing_execution_prices_leave_state_intact(model, action, target, prices):
    state = model.PortfolioState(FIRST, "USD", 40, {"AAA": 1})
    with pytest.raises(model.DataQualityError, match="MISSING_MODEL_PRICE"):
        model.book_rebalance(state, model.RebalancePlan(FIRST, action, target),
                             model.ModelClose(SECOND, "USD", prices), observed(SECOND), model.ModelCosts(0, 0))
    assert state.as_of == FIRST and state.cash == 40 and state.quantities == {"AAA": 1}


@pytest.mark.parametrize("price", [0, -1, float("inf"), float("nan"), True])
def test_invalid_prices_are_rejected_without_a_valuation(model, price):
    with pytest.raises(model.DataQualityError):
        model.ModelClose(SECOND, "USD", {"AAA": price})


@pytest.mark.parametrize("cash_rate", [-0.1, float("nan"), float("inf"), None])
def test_bad_cash_rates_are_not_treated_as_zero(model, cash_rate):
    with pytest.raises(model.DataQualityError, match="INVALID_TRADE_PARAMETER"):
        model.ModelCosts(0, 0, cash_yield_annual=cash_rate)


def test_inconsistent_currency_and_insufficient_nav_are_rejected(model):
    state = model.PortfolioState(FIRST, "USD", 100, {})
    plan = model.RebalancePlan(FIRST, "PROCEED", {"AAA": 1})
    with pytest.raises(model.DataQualityError, match="MODEL_CURRENCY_MISMATCH"):
        model.book_rebalance(state, plan, model.ModelClose(SECOND, "EUR", {"AAA": 1}), observed(SECOND),
                             model.ModelCosts(0, 0))
    with pytest.raises(model.DataQualityError, match="INSUFFICIENT_MODEL_NAV"):
        model.book_rebalance(state, plan, model.ModelClose(SECOND, "USD", {"AAA": 1}), observed(SECOND),
                             model.ModelCosts(10_000, 0))
    with pytest.raises(model.DataQualityError, match="INVALID_TRADE_PARAMETER"):
        model.PortfolioState(FIRST, "USD", -1, {"AAA": 2})
    assert state.cash == 100 and not state.quantities


@pytest.mark.parametrize(("weight", "prices", "error"), [
    (1e-18, {"AAA": 1e308}, "UNREPRESENTABLE_MODEL_TRADE"),
    (5e-324, {"AAA": 20}, "UNREPRESENTABLE_MODEL_TRADE"),
    (5e-324, {}, "MISSING_MODEL_PRICE"),
])
def test_positive_targets_must_have_a_price_and_representable_quantity(model, weight, prices, error):
    state = model.PortfolioState(FIRST, "USD", 100, {})
    plan = model.RebalancePlan(FIRST, "PROCEED", {"AAA": weight, "CASH": 1.0})
    with pytest.raises(model.DataQualityError, match=error):
        model.book_rebalance(state, plan, model.ModelClose(SECOND, "USD", prices),
                             observed(SECOND), model.ModelCosts(10, 5))
    assert state.cash == 100 and not state.quantities


def test_close_for_recognizably_different_venue_is_rejected(model):
    with pytest.raises(model.DataQualityError, match="UNSUPPORTED_TRADING_CALENDAR"):
        model.ModelClose(SECOND, "EUR", {"SXR8.DE": 10})


def test_near_one_weight_sum_cannot_finance_excess_purchases(model):
    state = model.PortfolioState(FIRST, "USD", 100, {})
    plan = model.RebalancePlan(FIRST, "PROCEED", {"AAA": 0.50000000001, "BBB": 0.5})
    with pytest.raises(model.DataQualityError, match="UNBALANCED_MODEL_BOOKING"):
        model.book_rebalance(state, plan, model.ModelClose(SECOND, "USD", {"AAA": 10, "BBB": 20}),
                             observed(SECOND), model.ModelCosts(0, 0))


@pytest.mark.parametrize(("cash", "quantity"), [(100, 5e-324), (5e-324, 100)])
def test_positive_assets_cannot_round_to_zero_weight(model, cash, quantity):
    state = model.PortfolioState(FIRST, "USD", cash, {"AAA": quantity})
    with pytest.raises(model.DataQualityError, match="UNREPRESENTABLE_MODEL_WEIGHT"):
        model.book_rebalance(state, model.RebalancePlan(FIRST, "SELL"),
                             model.ModelClose(SECOND, "USD", {"AAA": 1}), observed(SECOND), model.ModelCosts(0, 0))
    assert state.quantities == {"AAA": quantity} and state.cash == cash


def test_positive_target_cash_cannot_underflow(model):
    state = model.PortfolioState(FIRST, "USD", 1e-308, {})
    plan = model.RebalancePlan(FIRST, "PROCEED", {"AAA": 0.9999999999999999, "CASH": 1e-16})
    with pytest.raises(model.DataQualityError, match="UNREPRESENTABLE_MODEL_TRADE") as error:
        model.book_rebalance(state, plan, model.ModelClose(SECOND, "USD", {"AAA": 1}),
                             observed(SECOND), model.ModelCosts(0, 0))
    assert error.value.diagnostics[0]["field"] == "cash"


def test_positive_fee_cannot_round_to_no_nav_effect(model):
    state = model.PortfolioState(FIRST, "USD", 100, {})
    plan = model.RebalancePlan(FIRST, "PROCEED", {"AAA": 1})
    with pytest.raises(model.DataQualityError, match="UNREPRESENTABLE_MODEL_TRADE") as error:
        model.book_rebalance(state, plan, model.ModelClose(SECOND, "USD", {"AAA": 1}),
                             observed(SECOND), model.ModelCosts(1e-20, 0))
    assert error.value.diagnostics[0]["field"] == "costs"
