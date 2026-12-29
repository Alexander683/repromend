# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""`python -m repromend`: a mesma CLI do comando `repromend`, sem depender do PATH."""

from repromend.daemon.cli import app

if __name__ == "__main__":
    app()
