#!/usr/bin/env python3

# Imports
import argparse
import yaml
import subprocess

# Functions
def emit_command(yaml, owner, name, description, team, run=False):
    commands = [ 
        f"gh repo create WIFORCE/{name} -p WIFORCE/project-template -c --private -d \"{description}\"",
        f"gh api --method PUT /orgs/WIFORCE/teams/{team}/repos/WIFORCE/{name} -f permission=admin",
        f"gh api --method DELETE /repos/WIFORCE/{name}/collaborators/{owner}",
        f"cp {yaml} {name}/doc/",
        f"cd {name} && git add . && git commit -m 'Initial commit' && git push"
    ]
    for command in commands:
        print(f"Emitting command: {command}")
        if run:
            subprocess.run(command, shell=True, check=True)

# Emit commands
def main():
    parser = argparse.ArgumentParser(usage="python instantiate_template_repos.py <config.yaml>",
        description="Instantiate template repositories")
    parser.add_argument(
        "config",
        type=str,
        help="Path to the configuration file (YAML format) containing template repository information",
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Enact the commands instead of just printing them",
    )
    args = parser.parse_args()

    # Load the configuration file
    with open(args.config, "r") as f:
        config = yaml.safe_load(f)
    f.close()

    project=config.get("project")

    emit_command(
        yaml=args.config,
        owner=project.get("github_username"),
        name=project.get("id"),
        description=project.get("description"),
        team=project.get("team"),
        run=args.run
    )

# RUN
if __name__ == "__main__":    main()
