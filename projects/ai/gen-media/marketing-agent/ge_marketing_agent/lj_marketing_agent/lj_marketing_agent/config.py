# pylint: disable=line-too-long,broad-exception-caught,wrong-import-position,import-outside-toplevel,inconsistent-quotes,redefined-outer-name,logging-fstring-interpolation,missing-module-docstring,wrong-import-order,protected-access,undefined-variable
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os

BQ_DATASET: str = os.getenv("BQ_DATASET", "retail_analytics")

PROJECT_ID = os.getenv("GOOGLE_CLOUD_PROJECT", "your-project-id")
LOCATION = os.getenv(
    "GOOGLE_CLOUD_LOCATION", os.getenv("GOOGLE_CLOUD_REGION", "global")
)
GEMINI_MODEL_NAME = os.getenv("MODEL_NAME", "gemini-4-neon")
IMAGE_MODEL_NAME = os.getenv("IMAGE_MODEL_NAME", "gemini-3-pro-image")
