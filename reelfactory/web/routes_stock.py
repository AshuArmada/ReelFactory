"""Stock photo search and selection routes."""
from __future__ import annotations

from flask import render_template, request

from ..providers.stock import stock
from ..providers.stock.stock import StockError
from . import helpers as h
from .diagnostics import record_failure


def register(app, ctx):
    def _stock_ctx(slug: str, form=None) -> dict:
        return dict(
            slug=slug,
            query=(form.get("query", "").strip() if form else ""),
            orientation=(form.get("orientation") if form else None) or stock.DEFAULT_ORIENTATION,
            orientations=list(stock.ORIENTATIONS),
            sources=list(stock.SOURCES),
            chosen_sources=(form.getlist("source") if form else None) or list(stock.SOURCES),
            sharp=(form.get("sharp") == "on") if form else True,
            available=stock.configured(),
            setup_help=stock.setup_help(),
            have_photos=len(h._ordered_photo_names(ctx.products_root, slug)),
        )

    @app.get("/products/<slug>/photos/stock")
    def stock_find(slug):
        if not (ctx.products_root / slug / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        return render_template("stock_photos.html", **_stock_ctx(slug))

    @app.post("/products/<slug>/photos/stock")
    def stock_search(slug):
        if not (ctx.products_root / slug / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        stock_ctx = _stock_ctx(slug, request.form)
        sharp = stock_ctx["sharp"]
        results, error = [], None
        try:
            # Over-fetch when the size filter is on, so ticking "big enough"
            # still fills the screen instead of returning three photos.
            results = stock.search(
                stock_ctx["query"], count=h.STOCK_COUNT * (3 if sharp else 1),
                sources=stock_ctx["chosen_sources"], orientation=stock_ctx["orientation"],
            )
            if sharp:
                results = stock.only_sharp(results)
            results = results[:h.STOCK_COUNT]
        except StockError as exc:
            record_failure(exc)
            error = str(exc)
        return render_template(
            "stock_photos.html", **stock_ctx, results=results,
            notes=stock.review(results), searched=not error, error=error,
        )

    @app.post("/products/<slug>/photos/stock/add")
    def stock_add(slug):
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")

        # The chosen photos travel back as the hidden fields the results page
        # rendered, and only their URLs are fetched -- never a fresh search.
        # Re-running the query here could hand back a different set than the
        # one that was ticked, and stock APIs genuinely do reorder results.
        shown = h._app_attr("_stock_rows", h._stock_rows)(request.form)
        picked = set(request.form.getlist("pick"))
        chosen = [p for p in shown if p.key in picked]
        if not chosen:
            return render_template(
                "stock_photos.html", **_stock_ctx(slug, request.form),
                results=shown, notes=stock.review(shown), searched=True,
                error="Tick the photos you want before adding them.",
            ), 400

        skipped = []
        saved = stock.download(
            chosen, prod_dir / "photos",
            on_progress=lambda photo, path, err: err and skipped.append(err),
        )
        if saved:
            stock.record_credits(prod_dir, saved, request.form.get("query", ""))
        note = (f"Added {len(saved)} photo{'s' if len(saved) != 1 else ''} to the end of the list."
                if saved else "Nothing could be downloaded.")
        if skipped:
            note += f" {len(skipped)} could not be fetched: {skipped[0]}"
        return render_template("stock_photos.html", **_stock_ctx(slug, request.form),
                               results=shown, notes=stock.review(shown), searched=True, notice=note)

    # ------------------------------------------------------------------ build
