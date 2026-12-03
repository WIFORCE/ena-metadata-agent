# WIFORCE project-template

Generic template for projects that benefit from the support of the **Data and Computation Support Center**

## Purpose

Establish a standardised template to increase code re-usability. Make sure that common resources are easily found (_e.g._ HPC specific configurations) and re-used to speed up adoption of new technologies and lower the threshold to using large scale computation tools on High-Performance Centers.

## Usage

* The easiest is to just use that repository as a template when creating new repositories.

* Fork me and create Push-Requests (PR) if you would like to suggest new content.

## License

By default the repository will be licensed CC-BY-NC-SA-4.0. See the [deed](https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en) and the [legal text](https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode.en), but briefly, anyone will be free to share and adapt provided they give appriopriate credit, do not use the work for commercial applications and share their work alike. You are of course welcome to change the licensing scheme, see the [Creative Commons documentation](https://creativecommons.org/share-your-work/cclicenses/) and their [licence chooser](https://creativecommons.org/chooser/).

## Content

At the moment, very limited. It's mostly an empty shell with pre-defined directories and README.md placeholders.

### Pixi

Pixi is a the latest in a series of [package management tools](https://pixi.prefix.dev/latest/). It does not only support `python` but is polyglot. It allows for very easily reproducing project environments. While only used as a python package manager in this repository, it can much more; _i.e._ you can use it to handle the projects, linking github repositories, writing tasks, etc. See the [Development](#development) section below for example on how it is set up and used in this template directory.

### Python

The `src/python` directory contains a python script that can be used together with the YAML config file found in the `doc` directory to instantiate a repository from this template.

### YAML

YAML is [Yet Another Markup Language](https://en.wikipedia.org/wiki/YAML) often used for creating configuration files.

The YAML template can be used together with the python script aforementioned to instantiate a repository. But **MORE IMPORTANTLY**, it should be used to document the project and data that new repository will be associated with.

## Development

If you want to contribute to this repository, create a fork and generate push requests (PR).

If you want to create new YAML templates (or tinker the existing one) and the related python code:

1. [install pixi](https://pixi.prefix.dev/latest/installation/)
2. run the default environment installation: `pixi install`
3. test it: `pixi run python3 src/python/instantiate_template_repos.py`

If you want to test (not dry-run) the template instatiation code in the `src/python` directory, make sure to also have the [gh CLI](https://cli.github.com/) installed and to have authentified `gh auth login`.

## FAQ

* What's in it for me to use the template?

  A standardised format that increases data and code re-use. It also has the potential to increase visibility and prompt collaborations, as repositories will be hosted under the same "umbrella".
