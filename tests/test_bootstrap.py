import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bootstrap", ROOT / "scripts/bootstrap.py")
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.config = bootstrap.load_config()

    def test_configuration_rejects_invalid_activation_values(self):
        for key, value in (("alert_email", "eden@example,com"),
                           ("guardian_app_id", -1), ("guardian_app_id", 15368),
                           ("validator_app_id", 15368),
                           ("monthly_budget_usd", 500)):
            with self.subTest(key=key, value=value), tempfile.TemporaryDirectory() as tmp:
                config = copy.deepcopy(self.config)
                config[key] = value
                path = Path(tmp) / "config.json"
                path.write_text(json.dumps(config))
                with self.assertRaises(ValueError):
                    bootstrap.load_config(path)

    def test_project_is_alphabetical_idempotent_and_preserves_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = bootstrap.create_project(root, "Acme Business", "Web Store")
            self.assertEqual(target, root / "projects/A/acme-business/web-store")
            self.assertEqual(bootstrap.create_project(root, "Acme Business", "Web Store"), target)
            self.assertEqual(json.loads((target / "project.json").read_text())["client"],
                             "Acme Business")
            self.assertEqual(json.loads((target.parent / "client.json").read_text()),
                             {"client": "Acme Business"})

    def test_client_name_matching_structural_component_is_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = bootstrap.create_project(root, "Projects", "Projects")
            self.assertTrue((target / "project.json").exists())
            self.assertFalse((root / "projects/client.json").exists())
            self.assertFalse((target / "client.json").exists())

    def test_validator_and_guardian_must_be_distinct(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.config.update(validator_app_id=123456, guardian_app_id=123456)
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(self.config))
            with self.assertRaises(ValueError):
                bootstrap.load_config(path)

    def test_invalid_and_colliding_names_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("../", "", "x" * 81):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    bootstrap.create_project(root, name, "app")
            bootstrap.create_project(root, "Acme & Co", "app")
            with self.assertRaises(ValueError):
                bootstrap.create_project(root, "Acme Co", "app")
            with self.assertRaises(ValueError):
                bootstrap.create_project(root, "Acme Co", "different-app")

    def test_symlink_escape_and_metadata_symlinks_fail(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            (root / "projects").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(ValueError):
                bootstrap.create_project(root, "Acme", "app")
            (root / "projects").unlink()
            target = bootstrap.create_project(root, "Acme", "app")
            (target / "project.json").unlink()
            (target / "project.json").symlink_to(Path(outside) / "metadata.json")
            with self.assertRaises(ValueError):
                bootstrap.create_project(root, "Acme", "app")
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_directory_symlink_substitution_during_creation_fails(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            mkdir = bootstrap.os.mkdir

            def substitute(component, *args, **kwargs):
                mkdir(component, *args, **kwargs)
                if component == "acme":
                    directory = root / "projects/A/acme"
                    directory.rmdir()
                    directory.symlink_to(outside, target_is_directory=True)

            with patch.object(bootstrap.os, "mkdir", side_effect=substitute):
                with self.assertRaises(ValueError):
                    bootstrap.create_project(root, "Acme", "app")
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_ruleset_has_independent_guardian_and_no_bypass(self):
        with self.assertRaises(ValueError):
            bootstrap.ruleset(self.config)
        self.config["guardian_app_id"] = 123456
        self.config["validator_app_id"] = 654321
        policy = bootstrap.ruleset(self.config)
        self.assertEqual(policy["bypass_actors"], [])
        checks = policy["rules"][-1]["parameters"]
        self.assertTrue(checks["strict_required_status_checks_policy"])
        self.assertEqual(checks["required_status_checks"][1],
                         {"context": "guardian", "integration_id": 123456})
        self.assertEqual(checks["required_status_checks"][0],
                         {"context": "factory-validator", "integration_id": 654321})
        self.assertEqual(policy["rules"][-2]["parameters"]["required_approving_review_count"], 0)

    def test_live_bootstrap_fails_before_api_calls_without_prerequisites(self):
        with patch.object(bootstrap, "gh_api") as api:
            with self.assertRaises(ValueError):
                bootstrap.bootstrap_github(self.config)
            self.config["guardian_app_id"] = 123456
            self.config["validator_app_id"] = 654321
            with self.assertRaises(ValueError):
                bootstrap.bootstrap_github(self.config)
            api.assert_not_called()

    def test_github_bootstrap_reuses_ruleset_teams_and_project(self):
        self.config.update(guardian_app_id=123456, validator_app_id=654321,
                           alert_email="alerts@example.com")
        project = {"id": "P1", "title": self.config["project_title"]}

        def response(endpoint, method="GET", payload=None):
            if endpoint.endswith("/rulesets?per_page=100&page=1"):
                return [{"id": 42, "name": "factory-guardrails", "source_type": "Repository"}]
            if endpoint.endswith("/teams?per_page=100&page=1"):
                return [{"slug": team["name"]} for team in self.config["teams"]]
            if endpoint == "graphql" and "query(" in payload["query"]:
                return {"data": {"organization": {"id": "O1", "projectsV2": {
                    "nodes": [project], "pageInfo": {"hasNextPage": False}}}}}
            if endpoint == "graphql":
                return {"data": {"linkProjectV2ToRepository": {"repository": {"id": "R1"}}}}
            if method == "GET":
                return {"node_id": "R1"}
            return None

        with patch.object(bootstrap, "gh_api", side_effect=response) as api:
            self.assertEqual(bootstrap.bootstrap_github(self.config), "P1")
            calls = api.call_args_list
            self.assertEqual(calls[1].args[1], "PUT")
            self.assertTrue(calls[1].args[0].endswith("/rulesets/42"))
            self.assertFalse(any(call.args[0].endswith("/teams") for call in calls))
            self.assertFalse(any("createProjectV2" in str(call) for call in calls))

    def test_github_bootstrap_creates_project_after_paginated_lookup(self):
        self.config.update(guardian_app_id=123456, validator_app_id=654321,
                           alert_email="alerts@example.com")
        projects_queries = []

        def response(endpoint, method="GET", payload=None):
            if "per_page=" in endpoint:
                return []
            if endpoint == "graphql":
                query = payload["query"]
                if "query(" in query:
                    projects_queries.append(payload["variables"]["cursor"])
                    first_page = payload["variables"]["cursor"] is None
                    return {"data": {"organization": {"id": "O1", "projectsV2": {
                        "nodes": [], "pageInfo": {
                            "hasNextPage": first_page, "endCursor": "next"}}}}}
                if "createProjectV2" in query:
                    return {"data": {"createProjectV2": {"projectV2": {"id": "P2"}}}}
                return {"data": {"linkProjectV2ToRepository": {"repository": {"id": "R1"}}}}
            if method == "GET":
                return {"node_id": "R1"}
            return None

        with patch.object(bootstrap, "gh_api", side_effect=response) as api:
            self.assertEqual(bootstrap.bootstrap_github(self.config), "P2")
            self.assertEqual(projects_queries, [None, "next"])
            self.assertEqual(api.call_args_list[1].args[1], "POST")
            self.assertTrue(api.call_args_list[1].args[0].endswith("/rulesets"))

    def test_api_errors_do_not_enable_auto_merge(self):
        self.config.update(guardian_app_id=123456, validator_app_id=654321,
                           alert_email="alerts@example.com")
        with patch.object(bootstrap, "gh_api", side_effect=[
                [], bootstrap.subprocess.CalledProcessError(1, ["gh", "api"])]) as api:
            with self.assertRaises(bootstrap.subprocess.CalledProcessError):
                bootstrap.bootstrap_github(self.config)
            self.assertEqual(api.call_count, 2)
            self.assertTrue(api.call_args_list[-1].args[0].endswith("/rulesets"))

    def test_rest_pagination_does_not_truncate(self):
        first = [{"id": index} for index in range(100)]
        with patch.object(bootstrap, "gh_api", side_effect=[first, [{"id": 100}]]) as api:
            self.assertEqual(len(bootstrap.all_pages("orgs/example/teams")), 101)
            self.assertTrue(api.call_args_list[-1].args[0].endswith("page=2"))

    def test_app_privileges_are_separated(self):
        builder = json.loads((ROOT / "templates/github-app-factory.json").read_text())
        guardian = json.loads((ROOT / "templates/github-app-guardian.json").read_text())
        validator = json.loads((ROOT / "templates/github-app-validator.json").read_text())
        self.assertEqual(builder["default_permissions"]["checks"], "read")
        self.assertEqual(guardian["default_permissions"]["checks"], "write")
        self.assertEqual(guardian["default_permissions"]["contents"], "read")
        self.assertEqual(validator["default_permissions"]["checks"], "write")
        for app in (builder, guardian, validator):
            self.assertNotIn("administration", app["default_permissions"])
            self.assertFalse(app["hook_attributes"]["active"])

    def test_aws_budget_storage_and_identity_guards(self):
        template = json.loads((ROOT / "infrastructure/sandbox.json").read_text())
        resources = template["Resources"]
        budget = resources["MonthlyBudget"]["Properties"]["Budget"]
        self.assertEqual(budget["BudgetLimit"], {"Amount": 50, "Unit": "USD"})
        self.assertNotIn("CostFilters", budget)
        bucket = resources["ProjectsBucket"]["Properties"]
        self.assertTrue(all(bucket["PublicAccessBlockConfiguration"].values()))
        trust = resources["SandboxRole"]["Properties"]["AssumeRolePolicyDocument"]
        conditions = trust["Statement"][0]["Condition"]["StringEquals"]
        self.assertEqual(conditions["token.actions.githubusercontent.com:aud"], "sts.amazonaws.com")
        self.assertIn("environment:sandbox",
                      conditions["token.actions.githubusercontent.com:sub"]["Fn::Sub"])


if __name__ == "__main__":
    unittest.main()
