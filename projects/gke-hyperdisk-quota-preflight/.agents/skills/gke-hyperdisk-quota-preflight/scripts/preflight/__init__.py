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

"""Hyperdisk Balanced quota pre-flight validator for GKE scale-out plans.

The package calculates the deterministic worst-case regional Hyperdisk Balanced
capacity, IOPS, and throughput demand of a scale-out plan across GKE
ComputeClass priority rungs and compares the demand against regional and zonal
quota that the gcloud CLI reads, or against offline quota snapshots. Validators
in the preflight.validators package turn the results into findings and quota
increase requests (QIRs). The CLI writes JSON and Markdown reports, a
human-confirmed QIR script, and a bulk QIR CSV payload.
"""
