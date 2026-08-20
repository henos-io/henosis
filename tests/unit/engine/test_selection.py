from __future__ import annotations

from datetime import date, datetime

import cel
from cel import Context

from henosis.engine import selection
from henosis.engine.types import Entity


def test_cel_value_widens_bare_date_to_datetime() -> None:
    # Regression: the Rust `cel` bindings map datetime -> Timestamp but reject a
    # bare date ("Failed to convert Python object of type date to Value"), which
    # broke select/aggregate for any entity carrying a date-typed field (e.g.
    # TPC-H Order.order_date). Widen to midnight.
    assert selection._cel_value(date(1996, 1, 2)) == datetime(1996, 1, 2)


def test_cel_value_leaves_datetime_untouched() -> None:
    dt = datetime(1996, 1, 2, 3, 4, 5)
    assert selection._cel_value(dt) is dt


def test_activation_coerces_date_so_cel_can_bind_the_entity() -> None:
    # The reported failure: aggregate("entity.type == 'Order'", group_by=...)
    # raised at cel bind time because order_date is a date. The activation must
    # produce a dict the cel runtime accepts.
    e = Entity(
        type="Order",
        id="order:1",
        identity={"order_date": date(1996, 1, 2), "total_price": 173665.47},
    )
    activation = selection._activation(e)
    assert isinstance(activation["identity"]["order_date"], datetime)

    program = cel.compile("entity.type == 'Order' && entity.identity.total_price > 1000.0")
    assert program.execute(Context(variables={"entity": activation}, functions={})) is True
