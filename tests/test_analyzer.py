import json
from pathlib import Path

from leanqa.analyzer import analyze_project
from leanqa.analyzer.tests_import import translate
from leanqa.scenarios.generator import default_scenarios, localize_goto

FIXTURES = Path(__file__).parent / "fixtures"


def write(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def test_next_project(tmp_path):
    root = write(tmp_path, {
        "package.json": json.dumps({"scripts": {"dev": "next dev -p 4000"},
                                    "dependencies": {"next": "15", "react": "19"},
                                    "devDependencies": {"cypress": "13", "vitest": "2"}}),
        "pnpm-lock.yaml": "",
        "app/page.tsx": "export default function Home() { return null }",
        "app/(shop)/products/[id]/page.tsx": "export default function P() { return null }",
        "app/about/page.tsx": "export default function A() { return null }",
        "node_modules/x/index.js": "app.get('/should-not-appear', h)",
    })
    analysis = analyze_project(root, with_outline=False)
    assert "Next.js" in analysis["frameworks"] and "Cypress" in analysis["test_frameworks"]
    best = analysis["start"][0]
    assert (best["command"], best["port"], best["source"], best["base_url"]) == (
        "pnpm run dev", 4000, "package.json script “dev”", "http://localhost:4000")
    paths = {r["path"] for r in analysis["routes"]}
    assert {"/", "/about", "/products/:id"} <= paths and "/should-not-appear" not in paths


def test_backends_in_many_languages(tmp_path):
    root = write(tmp_path, {
        "manage.py": "", "requirements.txt": "Django==5.1\npytest\n",
        "shop/urls.py": "urlpatterns = [path('cart/', views.cart), path('item/<int:pk>/', views.item)]",
        "api/main.go": 'r.GET("/health", h)\nr.POST("/orders", h)',
        "go.mod": "require github.com/gin-gonic/gin v1.9",
        "routes/web.php": "Route::get('/dashboard', fn () => 1); Route::post('/login', X::class);",
        "composer.json": '{"require": {"laravel/framework": "^11"}}',
        "src/Hello.java": '@RestController @RequestMapping("/v9") class H { @GetMapping("/users/{id}") void u() {} }',
        "pom.xml": "<artifactId>spring-boot-starter-web</artifactId>",
        "app.rb": "get '/ruby' do\nend", "Gemfile": "gem 'sinatra'",
        "srv/Program.cs": 'app.MapGet("/weather", () => 1);',
        "lib/router.ex": 'get "/phoenix", PageController, :index',
    })
    analysis = analyze_project(root, with_outline=False)
    for name in ("Django", "Gin", "Laravel", "Spring Boot", "Sinatra"):
        assert name in analysis["frameworks"], name
    found = {(r["method"], r["path"]) for r in analysis["routes"]}
    for expected in [("GET", "/cart"), ("GET", "/item/:pk"), ("GET", "/health"), ("POST", "/orders"),
                     ("GET", "/dashboard"), ("POST", "/login"), ("GET", "/ruby"), ("GET", "/weather"),
                     ("GET", "/phoenix")]:
        assert expected in found, expected
    assert ("API", "/v9/users/:id") in found and not any(r["path"] == "/v9/v9" for r in analysis["routes"])
    assert analysis["start"][0]["command"].startswith("python manage.py runserver")
    assert set(analysis["languages"]) >= {"Python", "Go", "PHP", "Java", "Ruby", "C#", "Elixir"}


def test_demo_project_tests_are_imported():
    analysis = analyze_project(FIXTURES / "demo_site", with_outline=False)
    assert analysis["test_frameworks"] == ["Playwright"]
    assert analysis["start"][0]["port"] == 8765
    imported = {s["scenario"]["name"]: s["scenario"]["steps"] for s in analysis["tests"]["scenarios"]}
    assert imported["user can sign in"] == [
        {"goto": "/login"},
        {"fill": {"target": {"label": "Username"}, "value": "demo"}},
        {"fill": {"target": {"label": "Password"}, "value": "demo123"}},
        {"click": {"role": "button", "name": "Sign in"}},
        {"expect_url": "re:dashboard"},
        {"expect_visible": {"text": "Welcome back"}},
    ]
    sources = [s["source"] for s in default_scenarios(analysis)]
    assert sources.count("project-test") == 2 and sources.count("smart") == 8


def test_translate_cypress_selenium_and_python():
    steps, skipped = translate("""
        cy.visit('/login')
        cy.get('#email').type('a@b.c')
        cy.get('[data-testid=submit]')
          .click()
        cy.contains('Welcome').should('be.visible')
        cy.url().should('include', '/home')
    """)
    assert skipped == 0
    assert steps == [{"goto": "/login"}, {"fill": {"target": {"css": "#email"}, "value": "a@b.c"}},
                     {"click": {"testid": "submit"}}, {"expect_visible": {"text": "Welcome"}}, {"expect_url": "/home"}]
    steps, _ = translate('''
        page.goto("http://localhost:3000/login")
        page.get_by_role("button", name="Sign in").click()
        expect(page).to_have_url(re.compile(r".*dashboard"))
        driver.find_element(By.ID, "user").send_keys("demo")
    ''')
    assert steps == [{"goto": "http://localhost:3000/login"}, {"click": {"role": "button", "name": "Sign in"}},
                     {"expect_url": "re:.*dashboard"}, {"fill": {"target": {"css": "#user"}, "value": "demo"}}]
    assert localize_goto(steps[0]) == {"goto": "/login"}


def test_outline_reads_code(tmp_path):
    root = write(tmp_path, {"main.py": "class Shop:\n    pass\n\ndef checkout():\n    return 1\n"})
    outline = analyze_project(root)["outline"]
    if outline["available"] and outline["files"]:  # grammars download on first use; offline machines skip
        assert {"Shop", "checkout"} <= {s["name"] for s in outline["symbols"]}
