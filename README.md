# Sourcery

![Sourcery icon](icons/sourcery-48.png)

Sourcery is a graphical frontend to `slapt-src`, a utility to build and install
packages from source using SlackBuilds and/or SLKBUILDs. It is made for
[Salix](https://www.salixos.org) and Slackware, and is written in Python with
GTK+ 3.

![The main window of Sourcery, with the list of available SlackBuilds](screenshots/sourcery.png)

## Features

* Search the available SlackBuilds and see which are already installed
* View the description, files, dependencies and README of a SlackBuild
* Install, reinstall and remove several packages in one go, and change the order
  in which they are processed
* Set build options for each SlackBuild
* Resolve dependencies, for the repositories that support it. SlackBuilds from
  SlackBuilds.org do not include any dependency information
* Follow the build output while it runs, and read the build logs later
* Manage the SlackBuild sources and the working directory of `slapt-src`

## Installation

Sourcery needs Python 3.9 or later with PyGObject, GTK+ 3.22 or later, VTE 2.91,
[python-textconfig](https://github.com/gapan/textconfig), `slapt-src` and
`slapt-get`. Building it also needs gettext and intltool.

```sh
make
make install    # as root
```

See [INSTALL](INSTALL) for more details.

## Usage

Start "Sourcery SlackBuild Manager" from the applications menu, or run
`sourcery` as root. The first time, it offers to create the SlackBuild cache,
which needs a working internet connection.

These are the files it uses:

| Path | Contents |
| --- | --- |
| `/etc/sourcery.conf` | Settings of Sourcery itself |
| `/etc/slapt-get/slapt-srcrc` | Sources and working directory of `slapt-src` |
| `/var/log/sourcery` | Build logs |

Changing the sources or the working directory in the preferences rewrites
`slapt-srcrc`, and any comments in it are lost.

## Development

To run Sourcery from the source tree, without installing it, run `src/sourcery`
as root.

`make check` runs the tests in a virtual X server, and needs Xvfb. It does not
install any packages or need root.

## Translations

Translations are managed on
[Transifex](https://www.transifex.com/gapan/salix/).

## License

Sourcery is distributed under the GNU General Public License, version 3. See
[COPYING](COPYING).
