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
        for diet in ["nonveg","jain"]:
            token = c.post("/api/eval/token", json={"diet":diet}).json()["token"]
            c.headers["Authorization"] = "Bearer " + token
            assert c.get("/api/profile").json()["budget"] == 500
            rows = c.get("/api/restaurants?q=Chaat").json()
            assert any(r["id"] == "R001" and "description" not in r for r in rows)
            menu = c.get("/api/restaurants/R001/menu").json()
            if diet == "nonveg":
                assert len(menu) == 25 and menu[0]["id"] == "D0001"
            else:
                assert all(d["jain_friendly"] and d["veg_type"] == "veg" for d in menu)
        assert c.get("/api/restaurants/R999").status_code == 404
