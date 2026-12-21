"""CSV/TSV catalog import: parsing, strict validation, writing, CLI and web.

Nothing here renders or touches the network. Web tests use the normal
`project` fixture (a throwaway tmp_path project), never the real products/.
"""
from __future__ import annotations

import re

import pytest

from reelfactory import cli, importer
from reelfactory.config import Product, read_yaml

HEADER = "slug,name_en,name_hi,price,usp_en,spec:Seats,intent,template"


def test_csv_rows_map_to_product_fields_and_specs():
    rows = importer.parse_catalog(
        HEADER + "\n"
        'steel-rack,Steel Rack,स्टील रैक,₹2499,"Holds 200 kg|Rust proof",4,sell,bold\n'
    )
    assert len(rows) == 1 and rows[0].ok, rows[0].errors
    row = rows[0]
    assert row.slug == "steel-rack" and row.line == 2
    assert row.data["name_hi"] == "स्टील रैक"
    assert row.data["usp_en"] == ["Holds 200 kg", "Rust proof"]
    assert row.data["specs"] == {"Seats": "4"}
    assert row.data["template"] == "bold" and row.data["intent"] == "sell"
    assert "slug" not in row.data


def test_tsv_and_header_normalisation_and_newline_usps():
    text = ("﻿Slug\tName EN\tname-hi\tUSP_HI\tmust_say\n"
            'chair\tChair\tकुर्सी\t"आरामदायक\nमज़बूत"\tFree delivery|COD\n')
    rows = importer.parse_catalog(text)
    assert rows[0].ok, rows[0].errors
    assert rows[0].data["usp_hi"] == ["आरामदायक", "मज़बूत"]
    assert rows[0].data["must_say"] == ["Free delivery", "COD"]


@pytest.mark.parametrize("slug", ["../escape", "Upper", "a/b", "-dash", "dash-", "con", "with space", "x" * 81])
def test_unsafe_or_malformed_slugs_are_rejected(slug):
    rows = importer.parse_catalog(f'slug,name_en,name_hi\n"{slug}",A,ए\n')
    assert not rows[0].ok
    assert rows[0].slug == ""        # never carried forward to disk
    assert "slug" in rows[0].errors[0]


def test_duplicates_collisions_and_invalid_choices_are_flagged_per_row():
    text = ("slug,name_en,name_hi,intent,cta_action,template\n"
            "a,A,ए,,,\n"
            "a,A2,ए2,,,\n"
            "taken,T,ट,,,\n"
            "b,B,,,,\n"
            "c,C,सी,shout,,\n"
            "d,D,डी,,fax,\n"
            "e,E,ई,,,neon-nope\n"
            "good,Good,गुड,sell,call,\n")
    rows = {r.line: r for r in importer.parse_catalog(text, existing_slugs={"taken"})}
    assert "more than once" in rows[2].errors[0] and "more than once" in rows[3].errors[0]
    assert "already exists" in rows[4].errors[0]
    assert any("name_hi is required" in e for e in rows[5].errors)
    assert "intent" in rows[6].errors[0]
    assert "cta_action" in rows[7].errors[0]
    assert "template" in rows[8].errors[0]
    assert rows[9].ok


@pytest.mark.parametrize("text,message", [
    ("", "empty"),
    ("slug,name_en,name_hi,colour\nx,X,एक्स,red\n", "Unknown column"),
    ("slug,name_en\nx,X\n", "name_hi"),
    ("slug,name_en,name_hi,price,price\nx,X,एक्स,1,2\n", "more than once"),
])
def test_whole_file_problems_raise(text, message):
    with pytest.raises(ValueError, match=message):
        importer.parse_catalog(text)


def test_parse_never_touches_disk(tmp_path):
    importer.parse_catalog(HEADER + "\nnew-one,N,एन,,,,,\n", importer.existing_slugs(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_write_products_round_trips_through_product_load(tmp_path, photo_cache):
    root = tmp_path / "products"
    rows = importer.parse_catalog(
        HEADER + '\nsteel-rack,Steel Rack,स्टील रैक,₹2499,"Holds 200 kg|Rust proof",4,sell,bold\n')
    written = importer.write_products(rows, root)
    assert written == [(root / "steel-rack" / "product.yaml").resolve()]
    assert (root / "steel-rack" / "photos").is_dir()
    data = read_yaml(written[0])
    assert data["usp_en"] == ["Holds 200 kg", "Rust proof"] and data["specs"] == {"Seats": "4"}
    # With a photo added, the real loader accepts the folder as written.
    import shutil
    shutil.copy(next(photo_cache.glob("*.jpg")), root / "steel-rack" / "photos" / "1.jpg")
    prod = Product.load(root / "steel-rack")
    assert prod.name_hi == "स्टील रैक" and prod.template == "bold" and prod.price == "₹2499"


def test_write_is_all_or_nothing(tmp_path):
    root = tmp_path / "products"
    ok = importer.parse_catalog("slug,name_en,name_hi\na,A,ए\nb,B,बी\n")
    bad = importer.parse_catalog("slug,name_en,name_hi\na,A,ए\nb,B,\n")
    with pytest.raises(ValueError, match="problems"):
        importer.write_products(bad, root)
    assert not (root / "a").exists()
    (root / "b").mkdir(parents=True)          # appeared after the preview
    with pytest.raises(ValueError, match="already exist"):
        importer.write_products(ok, root)
    assert not (root / "a").exists()


def test_cli_import_previews_by_default_and_writes_with_flag(tmp_path, capsys):
    catalog = tmp_path / "catalog.csv"
    catalog.write_text("slug,name_en,name_hi,price\nrack,Rack,रैक,999\n", encoding="utf-8")
    root = tmp_path / "products"
    assert cli.main(["import", str(catalog), "--products", str(root)]) == 0
    assert "preview only" in capsys.readouterr().out
    assert not root.exists() or not any(root.iterdir())
    assert cli.main(["import", str(catalog), "--products", str(root), "--write"]) == 0
    assert (root / "rack" / "product.yaml").is_file()
    # Importing the same file again: the slug now collides, so it fails and writes nothing.
    assert cli.main(["import", str(catalog), "--products", str(root), "--write"]) == 1
    assert "already exists" in capsys.readouterr().out


def test_cli_import_returns_nonzero_on_validation_errors(tmp_path):
    catalog = tmp_path / "bad.tsv"
    catalog.write_text("slug\tname_en\tname_hi\nBad Slug\tX\tएक्स\n", encoding="utf-8")
    root = tmp_path / "products"
    assert cli.main(["import", str(catalog), "--products", str(root), "--write"]) == 1
    assert not root.exists() or not any(root.iterdir())


# ---------------------------------------------------------------------- web


def test_dashboard_links_to_import(client):
    html = client.get("/").get_data(as_text=True)
    assert 'href="/products/import"' in html and "Import CSV" in html


def test_web_preview_writes_nothing_then_confirm_creates(client, project):
    products = project / "products"
    page = client.get("/products/import")
    assert page.status_code == 200 and b"catalog_text" in page.data
    text = "slug,name_en,name_hi,price\nnew-rack,New Rack,नया रैक,1999\nnew-chair,Chair,कुर्सी,499\n"
    preview = client.post("/products/import", data={"catalog_text": text})
    html = preview.get_data(as_text=True)
    assert preview.status_code == 200 and "Create 2 products" in html
    assert not (products / "new-rack").exists()
    token = re.search(r'name="token" value="([0-9a-f]{64})"', html).group(1)
    created = client.post("/products/import/create",
                          data={"token": token, "expect_slug": ["new-rack", "new-chair"]})
    assert created.status_code == 302 and "notice=Created" in created.location
    assert read_yaml(products / "new-rack" / "product.yaml")["price"] == "1999"
    assert (products / "new-chair" / "photos").is_dir()


def test_web_upload_with_errors_offers_no_confirm(client, project):
    from io import BytesIO
    data = {"catalog": (BytesIO("slug,name_en,name_hi\ntest-rack,Dup,डुप\n".encode()), "c.csv")}
    html = client.post("/products/import", data=data, content_type="multipart/form-data").get_data(as_text=True)
    assert "already exists" in html and 'name="token"' not in html


def test_web_confirm_refuses_drift_and_bad_tokens(client, project):
    products = project / "products"
    text = "slug,name_en,name_hi\nlater,Later,लेटर\n"
    html = client.post("/products/import", data={"catalog_text": text}).get_data(as_text=True)
    token = re.search(r'name="token" value="([0-9a-f]{64})"', html).group(1)
    assert client.post("/products/import/create", data={"token": "0" * 64, "expect_slug": "later"}).status_code == 400
    assert client.post("/products/import/create", data={"token": token, "expect_slug": "other"}).status_code == 409
    (products / "later").mkdir()        # created elsewhere between preview and confirm
    response = client.post("/products/import/create", data={"token": token, "expect_slug": "later"})
    assert response.status_code == 409 and b"already exists" in response.data
    assert not (products / "later" / "product.yaml").exists()


def test_web_rejects_non_catalog_uploads(client):
    from io import BytesIO
    data = {"catalog": (BytesIO(b"x"), "photo.jpg")}
    response = client.post("/products/import", data=data, content_type="multipart/form-data")
    assert response.status_code == 400 and b".csv" in response.data
