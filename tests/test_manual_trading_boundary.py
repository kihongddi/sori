from stock import kiwoom_api, toss_api


def test_broker_clients_have_no_order_execution_functions():
    forbidden = ("buy_stock", "sell_stock", "cancel_order", "place_order", "submit_order")

    assert all(not hasattr(kiwoom_api, name) for name in forbidden)
    assert all(not hasattr(toss_api, name) for name in forbidden)
