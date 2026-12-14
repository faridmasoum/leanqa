"""Changed files mapped to the pages they can affect, read from the code (no app running)."""

from __future__ import annotations

from pathlib import Path

from leanqa.analyzer import analyze_project
from leanqa.analyzer.impact import routes_for_files
from leanqa.analyzer.recipes import suggest

FILES = {
    "artisan": "#!/usr/bin/env php\n",
    "composer.json": '{"require": {"laravel/framework": "^11.0"}}',
    "routes/web.php": """<?php
use App\\Http\\Controllers\\InvoiceController;
Route::get('/', function () { return view('welcome'); });
Route::view('/about', 'pages.about');
Route::middleware(['auth', 'verified'])->group(function () {
    Route::get('/dashboard', [DashboardController::class, 'show'])->name('dashboard');
    Route::get('/invoices/{kind}/{id}', [InvoiceController::class, 'show']);
});
Route::inertia('/settings', 'Settings/Index');
""",
    "app/Http/Controllers/InvoiceController.php": "<?php class InvoiceController { function show() { "
                                                  "return view('invoices.show'); } }",
    "app/Http/Controllers/DashboardController.php": "<?php class DashboardController { function show() { "
                                                    "return Inertia::render('Dashboard/Home'); } }",
    "resources/views/invoices/show.blade.php": "<h1>Invoice</h1>",
    "resources/views/pages/about.blade.php": "<h1>About</h1>",
    "resources/views/layouts/app.blade.php": "<html>@yield('content')</html>",
    "resources/js/Pages/Dashboard/Home.vue": "<template><h1>Home</h1></template>",
    "database/seeders/DatabaseSeeder.php": "<?php User::create(['email' => 'admin@example.test', "
                                           "'password' => bcrypt('secret'), 'role' => 'admin']);",
}


def project(root: Path) -> dict:
    for name, text in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return analyze_project(root, with_outline=False)


def test_routes_know_their_controller_view_and_sign_in(tmp_path):
    routes = {r["path"]: r for r in project(tmp_path)["routes"]}
    assert routes["/dashboard"]["controller"] == "DashboardController" and routes["/dashboard"]["auth"]
    assert routes["/invoices/:kind/:id"]["auth"]
    assert routes["/about"]["view"] == "pages.about" and not routes["/about"].get("auth")
    assert routes["/"]["view"] == "welcome"
    assert routes["/settings"]["component"] == "Settings/Index"


def test_changed_files_lead_to_their_pages(tmp_path):
    analysis = project(tmp_path)

    def paths(*changed: str) -> tuple[list[str], list[str]]:
        return routes_for_files(str(tmp_path), analysis, list(changed))

    assert paths("app/Http/Controllers/InvoiceController.php") == (["/invoices/:kind/:id"], [])
    assert paths("resources/views/invoices/show.blade.php") == (["/invoices/:kind/:id"], [])  # through the controller
    assert paths("resources/views/pages/about.blade.php") == (["/about"], [])  # Route::view
    assert paths("resources/js/Pages/Dashboard/Home.vue") == (["/dashboard"], [])  # Inertia page
    assert paths("resources/js/Pages/Settings/Index.vue") == (["/settings"], [])
    # a layout can change every page: not mapped, so the run tests everything; tests and docs change no page
    assert paths("resources/views/layouts/app.blade.php", "tests/Feature/X.php", "README.md") == \
        ([], ["resources/views/layouts/app.blade.php"])


def test_a_laravel_project_gets_a_throwaway_database_recipe(tmp_path):
    project(tmp_path)
    data, notes = suggest(str(tmp_path))
    app = data["app"]
    assert app["database"] == "disposable" and app["env"]["DB_CONNECTION"] == "sqlite"
    assert app["env"]["DB_DATABASE"] == "{tmp}/app.sqlite" and app["env"]["MAIL_MAILER"] == "log"
    assert "php artisan migrate --force --seed" in app["setup"]
    assert "{port}" in app["start"] and data["unattended"] is True
    assert data["signin"]["roles"]["admin"] == {"identifier_env": "QA_ADMIN_USER",
                                                "password_env": "QA_ADMIN_PASSWORD", "login_url": "/login"}
    assert "secret" not in str(data)  # a seeded password never ends up in the suggested file
