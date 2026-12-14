"""Test data read from a project's code: seeded accounts, fixed codes, values its tests send, validation rules."""

from __future__ import annotations

from pathlib import Path

from leanqa.analyzer.data_hints import find_data, signin_candidates
from leanqa.analyzer.detect import walk

FIXTURE = Path(__file__).parent / "fixtures" / "otp_app"


def test_finds_accounts_codes_values_and_rules():
    data = find_data(FIXTURE, list(walk(FIXTURE)))
    assert data["accounts"][0]["identifier"] == "09121112233"
    assert data["accounts"][0]["role"] == "superadmin"
    assert data["accounts"][0]["source"].endswith("AdminSeeder.php")
    assert data["otp"][0]["code"] == "424242"
    assert "config/otp.php" in data["otp"][0]["source"]
    assert data["codes"][0] == {"kind": "invite", "code": "INV42", "source": "database/seeders/AdminSeeder.php"}
    assert data["field_values"]["nickname"] == ["Sara"]
    rules = data["rules"]
    assert rules["code"] == {"required": True, "type": "digits", "length": 6}
    assert rules["phone"]["regex"] == r"^09\d{9}$"
    assert rules["age"]["min"] == 18 and rules["age"]["max"] == 99
    assert rules["plan"]["in"] == ["basic", "pro"]


def test_signin_candidates_put_the_seeded_account_first():
    data = find_data(FIXTURE, list(walk(FIXTURE)))
    found = signin_candidates(data)
    assert found["identifier"][0][0] == "09121112233"
    assert found["otp"][0][0] == "424242"
    assert found["extra"][0][0] == "INV42"


def test_odd_folders_never_raise(tmp_path):
    (tmp_path / "database" / "seeders").mkdir(parents=True)
    (tmp_path / "database" / "seeders" / "Broken.php").write_bytes(b"\xff\xfe <?php 'phone' => ")
    data = find_data(tmp_path, list(walk(tmp_path)))
    assert data["accounts"] == [] and data["rules"] == {}
