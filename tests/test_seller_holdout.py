import pandas as pd

from supplypulse.models.seller_holdout import ITEM_FIELDS, ORDER_FIELDS, evaluate, freeze_sellers, prepare_orders


def cohort():
    orders, items = [], []
    for seller, delivered in (("s1", "2018-02-22"), ("s2", "2018-02-20 16:05")):
        for i in range(5):
            order = f"{seller}-{i}"
            orders.append((order, f"2018-01-{i+10}", "2018-02-20", delivered))
            items.extend([(order, seller), (order, seller)])
    orders.extend([
        ("straddles", "2018-03-25", "2018-03-30", "2018-04-01"),
        ("on-time", "2018-04-01", "2018-04-13", "2018-04-13 23:52"),
        ("late", "2018-06-30 23:59", "2018-07-10", "2018-07-12"),
        ("unknown", "2018-04-05", "2018-04-25", None),
        ("too-late-to-evaluate", "2018-06-04", "2018-07-03", "2018-10-01"),
        ("new", "2018-06-04", "2018-06-23", "2018-06-22"),
        ("shared", "2018-06-04", "2018-06-23", "2018-06-22"),
    ])
    items.extend([("straddles", "s2"), ("on-time", "s1"), ("late", "s2"), ("unknown", "s1"),
                  ("too-late-to-evaluate", "s1"), ("new", "s3"), ("shared", "s1"), ("shared", "s2")])
    return pd.DataFrame(orders, columns=ORDER_FIELDS), pd.DataFrame(items, columns=ITEM_FIELDS)


def test_olist_future_deliveries_cannot_change_frozen_seller_ranking():
    orders, items = cohort()
    before = freeze_sellers(prepare_orders(orders, items))
    assert before.history_orders.tolist() == [5, 5]
    assert before.historical_rate.tolist() == [1.0, 0.0]
    assert before.seller_rule_flag.tolist() == [True, False]
    changed = orders.copy()
    changed.loc[changed.order_id.isin(["straddles", "on-time", "late"]), "order_delivered_customer_date"] = "2018-09-20"
    pd.testing.assert_frame_equal(before, freeze_sellers(prepare_orders(changed, items)))


def test_olist_evaluation_counts_orders_once_and_accounts_for_unobserved_outcomes():
    orders, items = cohort()
    result = evaluate(orders, items)
    assert result["all_future_orders"] == 6
    assert result["multi_or_unassigned_future_orders"] == result["future_orders_without_eligible_seller"] == 1
    assert result["unobserved_or_invalid_future_deliveries"] == 2
    assert result["evaluated_future_deliveries"] == 2 and result["late_deliveries"] == 1
    assert result["methods"]["seller_rule"]["late_flagged_orders"] == 0
    assert result["methods"]["historical_rate"]["missed_late_orders"] == 1
