# -*- coding: utf-8 -*-
"""Abaqus 2.7/3 entry point for a fixed plate extraction request."""
from __future__ import print_function

import io
import json
import os
import runpy
import sys


with io.open(sys.argv[-1], encoding="utf-8") as stream:
    request = json.load(stream)

odb_path = request["odb_path"]
output_dir = os.path.join(request["output_dir"], "extracted")
if sys.version_info[0] < 3:
    encoding = "mbcs" if os.name == "nt" else "utf-8"
    odb_path = odb_path.encode(encoding)
    output_dir = output_dir.encode(encoding)

extractor = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extract_odb.py")
sys.argv = [extractor, "extract", "--odb", odb_path, "--out", output_dir]
runpy.run_path(extractor, run_name="__main__")
