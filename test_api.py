from fastapi.testclient import TestClient
from sqlalchemy import create_engine
import database
import main


def test_flow(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    for module in (database, main):
        monkeypatch.setattr(module, "engine", engine)
    with TestClient(main.app) as c:
        database.initialize()
        data = {"email":"test@example.com","password":"test-password"}
        assert c.get("/api/profile").status_code == 401
        assert c.post("/api/auth/signup", json=data).status_code == 201
        assert c.post("/api/auth/signup", json=data).status_code == 409
        assert c.post("/api/auth/login", json=data | {"password":"wrong-pass"}).status_code == 401
        token = c.post("/api/auth/login", json=data).json()["access_token"]
        c.headers["Authorization"] = "Bearer " + token
        c.patch("/api/profile", json={"budget":250})
        assert c.get("/api/profile").json()["budget"] == 250
        for diet in ["veg", "jain", "eggetarian", "nonveg"]:
            eval_res = c.post("/api/eval/token", json={"diet": diet}).json()
            assert set(eval_res.keys()) == {"token"}
            token = eval_res["token"]
            c.headers["Authorization"] = "Bearer " + token
            assert c.get("/api/profile").json()["budget"] == 500
            rows = c.get("/api/restaurants?q=Chaat").json()
            assert any(r["id"] == "R001" and "description" not in r for r in rows)
            rated = c.get(f"/api/restaurants?min_rating={rows[0]['rating']}").json()
            assert all(r["rating"] >= rows[0]["rating"] for r in rated)
            menu = c.get("/api/restaurants/R001/menu").json()
            if diet == "nonveg":
                assert len(menu) == 25 and menu[0]["id"] == "D0001"
            elif diet == "eggetarian":
                assert all(d["veg_type"] in ("veg", "egg") for d in menu)
            elif diet == "veg":
                assert all(d["veg_type"] == "veg" for d in menu)
            else:
                assert all(d["jain_friendly"] and d["veg_type"] == "veg" for d in menu)
        searched = c.get(f"/api/search?cuisine={rows[0]['cuisine']}&min_rating={rows[0]['rating']}&max_spice_level=3").json()["items"]
        assert all(
            rows[0]["cuisine"].casefold() in d["cuisine"].casefold()
            and d["restaurant_rating"] >= rows[0]["rating"]
            and d["spice_level"] <= 3
            for d in searched
        )
        assert c.get("/api/restaurants/R999").status_code == 404
