from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CI = (ROOT / ".github/workflows/backend-tests.yml").read_text(encoding="utf-8")
FULL = (ROOT / ".github/workflows/full-verification.yml").read_text(encoding="utf-8")
PLAYWRIGHT_CI = (ROOT / "tests/browser/playwright.ci.config.mjs").read_text(encoding="utf-8")
BROWSER_OUTPUT = (ROOT / "tests/browser/fixtures/run-evidence.mjs").read_text(encoding="utf-8")
BROWSER_RECEIPT = (ROOT / "tests/browser/fixtures/run-receipt.mjs").read_text(encoding="utf-8")
BROWSER_LAUNCHER = "node tests/browser/fixtures/run-receipt.mjs"


def test_pull_request_ci_requires_both_legacy04_suites_even_in_draft() -> None:
    assert "frontend:\n    if: github.event_name == 'pull_request'" in CI
    pytest_job = CI.split("  pytest:\n", 1)[1].split("  legacy04:\n", 1)[0]
    assert "if: always() && github.event_name == 'pull_request'" in pytest_job
    assert "needs: legacy04" in pytest_job
    assert "LEGACY04_RESULT: ${{ needs.legacy04.result }}" in pytest_job
    assert 'test "$LEGACY04_RESULT" = success' in pytest_job
    legacy04 = CI.split("  legacy04:\n", 1)[1].split("  deploy-test:\n", 1)[0]
    assert "if: github.event_name == 'pull_request'" in legacy04
    assert "github.event.pull_request.draft" not in legacy04
    assert "suite: [clean, upgrade]" in legacy04
    for suite in ("clean", "upgrade"):
        assert f"if: matrix.suite == '{suite}'" in legacy04
        assert f"--run-integration -s tests/integration/test_legacy04_{suite}_db.py" in legacy04
    for regression in ("runtime_schema", "admin_journey"):
        assert f"tests/integration/test_legacy04_{regression}_db.py" in legacy04
    assert "Integration tests" not in CI
    assert "Browser acceptance (isolated bootstrap 10.2)" not in CI


def test_draft_defers_release_gate_until_ready_for_review() -> None:
    assert "types: [opened, reopened, synchronize, ready_for_review]" in CI
    release_step = CI.split("      - name: Verify application release", 1)[1].split(
        "      - name: Explain deferred draft release", 1
    )[0]
    assert "if: github.event.pull_request.draft == false" in release_step
    deferred_step = CI.split("      - name: Explain deferred draft release", 1)[1].split(
        "      - uses: actions/setup-node@v4", 1
    )[0]
    assert "if: github.event.pull_request.draft == true" in deferred_step


def test_full_verification_runs_only_for_ready_pull_request_heads() -> None:
    assert "pull_request:" in FULL
    assert "types: [opened, reopened, synchronize, ready_for_review]" in FULL
    assert "integration:\n    if: github.event.pull_request.draft == false" in FULL
    assert "browser:\n    if: github.event.pull_request.draft == false" in FULL
    assert "converted_to_draft" not in FULL
    assert "run-full-verification" not in FULL
    assert "Require run-full-verification label" not in FULL
    assert "labeled" not in FULL
    assert "workflow_dispatch:" not in FULL
    for step in ("Integration tests", "Browser acceptance — fast lane"):
        assert f"- name: {step}" in FULL
    assert "- name: Unit tests" not in FULL
    assert "- name: HTTP contract smoke tests" not in FULL


def test_full_verification_cancels_obsolete_run_for_same_pull_request() -> None:
    assert "group: full-verification-${{ github.event.pull_request.number }}" in FULL
    assert "cancel-in-progress: true" in FULL


def test_fast_suites_are_not_duplicated_by_full_verification() -> None:
    for step in ("Unit tests", "HTTP contract smoke tests"):
        assert f"- name: {step}" in CI
        assert f"- name: {step}" not in FULL


def test_full_verification_parallelizes_integration_and_browser_runtime() -> None:
    assert "integration:" in FULL
    assert "browser:" in FULL
    assert "fail-fast: false" in FULL
    for shard in ("1/4", "2/4", "3/4", "4/4"):
        assert f'shard: "{shard}"' in FULL
    assert "BROWSER_SUITE: runtime" in FULL
    assert f"run: {BROWSER_LAUNCHER} --shard=${{{{ matrix.shard }}}}" in FULL
    assert "'--fully-parallel', ...args" in BROWSER_RECEIPT


def test_full_verification_preserves_required_aggregate_check() -> None:
    aggregate = FULL.split("  full-verification:", 1)[1]
    assert "if: always() && github.event.pull_request.draft == false" in aggregate
    assert "needs: [integration, browser]" in aggregate
    assert 'test "$INTEGRATION_RESULT" = "success"' in aggregate
    assert 'test "$BROWSER_RESULT" = "success"' in aggregate


def test_browser_lanes_keep_all_specs_and_separate_evidence() -> None:
    assert "BROWSER_SUITE: fast" in FULL
    assert "BROWSER_SUITE: runtime" in FULL
    assert "tests/browser/auth-r03.spec.mjs" not in FULL
    assert "tests/browser/adm28-real.spec.mjs" not in FULL
    assert "tests/browser/path29-participant.spec.mjs" not in FULL
    assert "browserSuite === 'runtime' ? 'runtime.spec.mjs' : '*.spec.mjs'" in PLAYWRIGHT_CI
    assert "browserSuite === 'fast' ? 'runtime.spec.mjs' : undefined" in PLAYWRIGHT_CI
    assert '...baseConfig' in PLAYWRIGHT_CI
    assert "process.env.GITHUB_ACTIONS === 'true'" in BROWSER_OUTPUT
    assert "evidencePath('.test-stand/browser-output')" in BROWSER_OUTPUT
    assert "publication: evidencePath(browserPublication)" in BROWSER_OUTPUT
    assert "if: always() && matrix.lane != 'adm04'\n        uses: actions/upload-artifact@v4" in FULL
    assert "if: always() && matrix.lane == 'adm04'\n        uses: actions/upload-artifact@v4" in FULL
    assert "adm04-specialist-finish adm04-student-finish" in FULL
    for path in ('run-status.json', 'run-receipt.json', 'browser-results.json'):
        assert f'.test-stand/browser-public/{path}' in FULL
    for path in ('.test-stand/browser-output/', '.test-stand/browser-results.json'):
        assert path not in FULL
    assert f"run: {BROWSER_LAUNCHER}\n" in FULL
    assert "'--config', 'tests/browser/playwright.ci.config.mjs'" in BROWSER_RECEIPT
    assert "full-verification-browser-${{ matrix.lane }}" in FULL
    assert "playwright-chromium-${{ runner.os }}-${{ hashFiles('package-lock.json') }}" in FULL


def test_main_push_deploys_without_repeating_pre_merge_checks() -> None:
    deploy = CI.split("  deploy-test:", 1)[1]
    assert "if: github.event_name == 'push' && github.ref == 'refs/heads/main'" in deploy
    assert "needs:" not in deploy
    assert "workflow_dispatch:" not in CI
    assert "- name: Verify merged application release" in deploy
    assert "python scripts/check_release_version.py --base-ref HEAD^" in deploy
    assert deploy.index("Verify merged application release") < deploy.index("Configure SSH")


def test_main_deploy_no_longer_provisions_specialist_research() -> None:
    assert 'assign_specialist_research_test' not in CI
    assert 'TEST_RESEARCH_06_SUBJECT_SHA256' not in CI


def test_integration_has_explicit_owned_stand_admin_on_same_ci_postgres() -> None:
    integration = FULL.split('  integration:', 1)[1].split('  browser:', 1)[0]
    assert 'TEST_DATABASE_URL: postgresql://pytest:pytest@127.0.0.1:5432/agent4k_pytest' in integration
    assert 'STAND_ADMIN_URL: postgresql://pytest:pytest@127.0.0.1:5432/postgres' in integration


def test_frontend_ci_runs_harness_receipt_regressions_once() -> None:
    command = 'node --test tests/unit/test_assessment_preparation_receipt.mjs tests/unit/test_assessment_receipt_file.mjs'
    assert CI.count(command) == 1
    assert '- name: Harness receipt regressions' in CI
