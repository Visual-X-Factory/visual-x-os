#!/usr/bin/env python3
"""Bootstrap repository policy and deterministic client project directories."""

import argparse
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_config(path=ROOT / "factory.json"):
    config = json.loads(path.read_text())
    for key in ("organization", "repository"):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", config[key]):
            raise ValueError(f"Invalid {key}")
    if config["monthly_budget_usd"] != 50:
        raise ValueError("The factory budget must be USD 50")
    email = config["alert_email"]
    if email is not None and not re.fullmatch(r"[^@\s,]+@[^@\s,]+\.[^@\s,]+", email):
        raise ValueError("Configure a valid alert_email; commas are not valid")
    for key in ("validator_app_id", "guardian_app_id"):
        app_id = config[key]
        if app_id is not None and (type(app_id) is not int or app_id <= 0 or app_id == 15368):
            raise ValueError(f"{key} must identify an App independent of GitHub Actions")
    if (config["validator_app_id"] is not None
            and config["validator_app_id"] == config["guardian_app_id"]):
        raise ValueError("Validator and guardian must use separate Apps")
    if config["required_checks"] != ["factory-validator", "guardian"]:
        raise ValueError("Both validator and guardian checks are required")
    for team in config["teams"]:
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", team["name"]):
            raise ValueError("Team names must be lowercase slugs")
        if team["permission"] not in ("pull", "push"):
            raise ValueError("Factory teams cannot receive administrative access")
    return config


def slug(value):
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    result = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    if not result or len(result) > 80:
        raise ValueError("Names must produce a nonempty slug of at most 80 characters")
    return result


def create_project(root, client, project):
    """Create projects/<first-letter>/<business-name>/<project-name> safely."""
    root = root.resolve()
    client_slug, project_slug = slug(client), slug(project)
    target = root / "projects" / client_slug[0].upper() / client_slug / project_slug
    # Linux directory descriptors prevent symlink substitutions between operations.
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for index, component in enumerate(
                ("projects", client_slug[0].upper(), client_slug, project_slug)):
            try:
                os.mkdir(component, dir_fd=descriptor)
            except FileExistsError:
                pass
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            if index == 2:
                ensure_metadata(descriptor, "client.json", {"client": client})
        ensure_metadata(descriptor, "project.json",
                        {"client": client, "project": project, "environment": "sandbox"})
    except OSError as error:
        raise ValueError("Sandbox paths must be accessible without following symlinks") from error
    finally:
        os.close(descriptor)
    return target


def ensure_metadata(directory, name, expected):
    try:
        descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=directory)
    except FileExistsError:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
        with os.fdopen(descriptor) as source:
            if json.load(source) != expected:
                raise ValueError("Names collide with an existing client/project")
    else:
        with os.fdopen(descriptor, "w") as output:
            output.write(json.dumps(expected, indent=2) + "\n")


def ruleset(config):
    if config["guardian_app_id"] is None or config["validator_app_id"] is None:
        raise ValueError("Install independent validator/guardian Apps and configure their IDs")
    return {
        "name": "factory-guardrails",
        "target": "branch",
        "enforcement": "active",
        "bypass_actors": [],
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": {
                "required_approving_review_count": 0,
                "dismiss_stale_reviews_on_push": True,
                "require_code_owner_review": False,
                "require_last_push_approval": False,
                "required_review_thread_resolution": True
            }},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": "factory-validator", "integration_id": config["validator_app_id"]},
                    {"context": "guardian", "integration_id": config["guardian_app_id"]}
                ]
            }}
        ]
    }


def gh_api(endpoint, method="GET", payload=None):
    command = ["gh", "api", endpoint, "--method", method]
    if payload is not None:
        command += ["--input", "-"]
    result = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                            text=True, capture_output=True, check=True)
    return json.loads(result.stdout) if result.stdout.strip() else None


def all_pages(endpoint):
    items, page = [], 1
    while True:
        separator = "&" if "?" in endpoint else "?"
        batch = gh_api(f"{endpoint}{separator}per_page=100&page={page}")
        items.extend(batch)
        if len(batch) < 100:
            return items
        page += 1


def bootstrap_github(config):
    """Explicitly apply settings using the operator's authenticated gh CLI."""
    policy = ruleset(config)
    if config["alert_email"] is None:
        raise ValueError("Confirm and configure alert_email before live bootstrap")
    org, repo = config["organization"], config["repository"]
    endpoint = f"repos/{org}/{repo}"
    # Apply protection first; never enable auto-merge before the guardian gate exists.
    existing = all_pages(f"{endpoint}/rulesets")
    matching = [item for item in existing if item["name"] == policy["name"]
                and item.get("source_type") == "Repository"]
    if len(matching) > 1:
        raise ValueError("Multiple factory rulesets found; reconcile them before applying")
    if matching:
        gh_api(f"{endpoint}/rulesets/{matching[0]['id']}", "PUT", policy)
    else:
        gh_api(f"{endpoint}/rulesets", "POST", policy)
    gh_api(endpoint, "PATCH", {"allow_auto_merge": True, "allow_squash_merge": True,
                             "allow_merge_commit": False, "allow_rebase_merge": False,
                             "delete_branch_on_merge": True})
    existing_teams = {team["slug"]: team for team in all_pages(f"orgs/{org}/teams")}
    for team in config["teams"]:
        name = team["name"]
        if name not in existing_teams:
            gh_api(f"orgs/{org}/teams", "POST", {"name": name, "privacy": "closed"})
        gh_api(f"orgs/{org}/teams/{name}/repos/{org}/{repo}", "PUT",
               {"permission": team["permission"]})
    query = """
    query($org:String!,$cursor:String) {
      organization(login:$org) {
        id projectsV2(first:100,after:$cursor) {
          nodes { id title } pageInfo { hasNextPage endCursor }
        }
      }
    }
    """
    projects, cursor = [], None
    while True:
        data = gh_api("graphql", "POST", {"query": query, "variables": {
            "org": org, "cursor": cursor}})
        if data.get("errors"):
            raise ValueError("Projects v2 query failed")
        organization = data["data"]["organization"]
        page = organization["projectsV2"]
        projects.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    matches = [project for project in projects if project["title"] == config["project_title"]]
    if len(matches) > 1:
        raise ValueError("Multiple matching Projects v2 boards; use a unique project_title")
    if matches:
        project_id = matches[0]["id"]
    else:
        mutation = """mutation($owner:ID!,$title:String!) {
          createProjectV2(input:{ownerId:$owner,title:$title}) { projectV2 { id } }
        }"""
        data = gh_api("graphql", "POST", {"query": mutation, "variables": {
            "owner": organization["id"], "title": config["project_title"]}})
        if data.get("errors"):
            raise ValueError("Projects v2 creation failed")
        project_id = data["data"]["createProjectV2"]["projectV2"]["id"]
    repository_id = gh_api(endpoint)["node_id"]
    mutation = """mutation($project:ID!,$repo:ID!) {
      linkProjectV2ToRepository(input:{projectId:$project,repositoryId:$repo}) {
        repository { id }
      }
    }"""
    result = gh_api("graphql", "POST", {"query": mutation, "variables": {
        "project": project_id, "repo": repository_id}})
    if result.get("errors"):
        raise ValueError("Projects v2 repository linking failed")
    return project_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "factory.json")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("validate")
    github = subcommands.add_parser("github")
    github.add_argument("--apply", action="store_true")
    project = subcommands.add_parser("project")
    project.add_argument("--client", required=True)
    project.add_argument("--name", required=True)
    args = parser.parse_args()
    config = load_config(args.config)
    if args.command == "validate":
        print("Factory configuration valid; live activation prerequisites may still be unset.")
    elif args.command == "project":
        print(create_project(ROOT, args.client, args.name))
    elif args.apply:
        print(bootstrap_github(config))
    else:
        print(json.dumps(ruleset(config), indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(f"Bootstrap failed: {error}", file=sys.stderr)
        sys.exit(1)
