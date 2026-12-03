"""A time for one dinner when editing the week. Google and search are faked."""

from __future__ import annotations

from test_busy_days import MON, TZ, cal, hit, save  # noqa: F401  (fixtures + helpers)


def post(client, **body):
    return client.post("/api/plan/slot", json={"date": MON.isoformat(), "timezone_name": TZ, **body})


def test_a_picked_recipe_ends_at_dinner_time_even_on_a_full_evening(client, cal):
    save("a", "Dinner A", minutes=30)
    free = post(client, recipe_id="a").json()
    assert free["fits"] is True and free["title"] == "Dinner A" and free["minutes"] == 30
    cal.busy[MON] = [("06:00", "21:00")]
    full = post(client, recipe_id="a").json()
    assert full["fits"] is False and full["end"].startswith(f"{MON}T18:00")


def test_swap_suggests_a_different_dinner(client, cal):
    for i in range(3):
        save(f"r{i}", f"Dinner {i}")
        cal.hits.append(hit(f"r{i}", f"Dinner {i}"))
    assert post(client, exclude=["r0", "r1"]).json()["recipe_id"] == "r2"
    assert post(client, exclude=["r0", "r1", "r2"]).status_code == 409
