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
"""Deterministic multi-page PDF generator for Pricing Calculator tests."""

from pathlib import Path

_PAGE_1: tuple[str, ...] = (
    "Cost Estimate Summary As of Jun 8, 2026 - 4:38 PM",
    "Prices in USD",
    "AI & ML $49,342.10",
    "Prediction - DEV (Prediction) $12,335.53",
    "Service typePrediction",
    "Number of nodes1 N/A",
    "Number of models to serve4 N/A",
    "Average hours per month each node is running730 Hours N/A",
    "Machine typea2-highgpu-1g, vCPUs: 12, RAM: 85 GB $2,483.15",
    "AcceleratorA100 40GB $9,852.37",
    "RegionIowa (us-central1) N/A",
    "Accelerator TypeGPU N/A",
    "Number of accelerators per node1 N/A",
    "Type of predictionOnline N/A",
    "Prediction - HOM (Prediction) $12,335.53",
    "Service typePrediction",
    "Number of nodes1 N/A",
    "Number of models to serve4 N/A",
    "Average hours per month each node is running730 Hours N/A",
    "Machine typea2-highgpu-1g, vCPUs: 12, RAM: 85 GB $2,483.15",
    "AcceleratorA100 40GB $9,852.37",
    "RegionIowa (us-central1) N/A",
    "Accelerator TypeGPU N/A",
    "Number of accelerators per node1 N/A",
    "Type of predictionOnline N/A",
    "Prediction - PRD (Prediction) $24,671.05",
    "Service typePrediction",
    "Number of nodes1 N/A",
    "Number of models to serve4 N/A",
    "Average hours per month each node is running730 Hours N/A",
    "Machine typea2-highgpu-2g, vCPUs: 24, RAM: 170 GB $4,966.31",
    "AcceleratorA100 40GB $19,704.74",
    "RegionIowa (us-central1) N/A",
    "Accelerator TypeGPU N/A",
    "Number of accelerators per node2 N/A",
    "Type of predictionOnline N/A",
    "COMPUTE $41,413.12",
    "GKE - DEV (Kubernetes Engine) $5,536.94",
    "Service typeGKE",
    "Number of Zonal clusters1 $73.00",
    "Boot disk typeBalanced persistent disk N/A",
    "Boot disk size (GiB)200 GiB $180.00",
    "Node-time4380 Hours N/A",
    "Machine typen1-standard-16, vCPUs: 16, RAM: 60 GB $5,283.94",
    "Total estimated cost$152,273.30/ mo",
    "Next steps",
    "Request a custom quoteConnect with our sales team for discounts.",
    "Start your proof of conceptSign up for Google Cloud free credits.",
    "Download .csv Duplicate estimate Contact sales Get started",
)

_PAGE_2: tuple[str, ...] = (
    "Number of Nodes6 N/A",
    "Operating System / SoftwareFree: Container-optimized N/A",
    "Kubernetes EditionGKE N/A",
    "Provisioning model Regular N/A",
    "Enable Confidential GKE Nodesfalse N/A",
    "Add sustained use discountsfalse N/A",
    "Add GPUsfalse N/A",
    "Local SSDNone N/A",
    "RegionSao Paulo (southamerica-east1) N/A",
    "Committed use discount optionsNone N/A",
    "GKE - HOM (Kubernetes Engine) $15,565.69",
    "Service typeGKE",
    "Number of Zonal clusters1 $73.00",
    "Node-time4380 Hours N/A",
    "GPU Model NVIDIA T4 N/A",
    "Number of GPUs2 $4,204.80",
    "Local SSD2x375 GB $540.00",
    "Boot disk typeBalanced persistent disk N/A",
    "Boot disk size (GiB)200 GiB $180.00",
    "Machine typen1-standard-32, vCPUs: 32, RAM: 120 GB $10,567.89",
    "Number of Nodes6 N/A",
    "Operating System / SoftwareFree: Container-optimized N/A",
    "Kubernetes EditionGKE N/A",
    "Add GPUstrue N/A",
    "RegionSao Paulo (southamerica-east1) N/A",
    "Committed use discount optionsNone N/A",
    "GKE - PRD (Kubernetes Engine) $20,310.49",
    "Service typeGKE",
    "Number of Zonal clusters1 $73.00",
    "Node-time4380 Hours N/A",
    "GPU Model NVIDIA T4 N/A",
    "Number of GPUs4 $8,409.60",
    "Local SSD4x375 GB $1,080.00",
    "Boot disk typeBalanced persistent disk N/A",
    "Boot disk size (GiB)200 GiB $180.00",
    "Machine typen1-standard-32, vCPUs: 32, RAM: 120 GB $10,567.89",
    "Number of Nodes6 N/A",
    "Operating System / SoftwareFree: Container-optimized N/A",
    "Kubernetes EditionGKE N/A",
    "Add GPUstrue N/A",
    "RegionSao Paulo (southamerica-east1) N/A",
    "DATA ANALYTICS $3,525.39",
    ("Composer - DEV (Managed Service for Apache Airflow) $1,175.13"),
    "Service typeManaged Airflow (Gen 3)",
)

_PAGE_3: tuple[str, ...] = (
    "Airflow database storage (GiB)1 GiB $0.27",
    "Environment sizeLarge N/A",
    "Number of Airflow Schedulers1 N/A",
    "Average number of Airflow Workers1 N/A",
    "Number of Airflow Web Servers1 N/A",
    "Number of Airflow Triggerers1 N/A",
    "Number of Airflow DAG Processors1 $1,174.86",
    "LocationSao Paulo (southamerica-east1) N/A",
    "Highly Resilientfalse N/A",
    "Number of hours per month the environment is running730 Hours N/A",
    "1000 mCPU per Airflow Scheduler0.5 N/A",
    "Memory per Airflow Scheduler (GiB)1 N/A",
    "1000 mCPU per Airflow DAG Processor0.5 N/A",
    "Memory per Airflow DAG Processor (GiB)1 N/A",
    "1000 mCPU per Airflow Worker0.5 N/A",
    "Memory per Airflow Worker (GiB)1 N/A",
    "1000 mCPU per Airflow Web Server0.5 N/A",
    "Memory per Airflow Web Server (GiB)2 N/A",
    "1000 mCPU per Airflow Triggerer0.5 N/A",
    "Memory per Airflow Triggerer (GiB)1 N/A",
    ("Composer - HML (Managed Service for Apache Airflow) $1,175.13"),
    "Service typeManaged Airflow (Gen 3)",
    "Airflow database storage (GiB)1 GiB $0.27",
    "Environment sizeLarge N/A",
    "Number of Airflow Schedulers1 N/A",
    "Average number of Airflow Workers1 N/A",
    "Number of Airflow Web Servers1 N/A",
    "Number of Airflow Triggerers1 N/A",
    "Number of Airflow DAG Processors1 $1,174.86",
    "LocationSao Paulo (southamerica-east1) N/A",
    "Highly Resilientfalse N/A",
    "Number of hours per month the environment is running730 Hours N/A",
    "1000 mCPU per Airflow Scheduler0.5 N/A",
    "Memory per Airflow Scheduler (GiB)1 N/A",
    "The amount of storage allocated to each Airflow Scheduler1 N/A",
    "1000 mCPU per Airflow DAG Processor0.5 N/A",
    "Memory per Airflow DAG Processor (GiB)1 N/A",
    "The amount of storage allocated to each Airflow DAG Processor1 N/A",
    "1000 mCPU per Airflow Worker0.5 N/A",
    "Memory per Airflow Worker (GiB)1 N/A",
    "Storage per Airflow Worker (GiB)1 N/A",
    "1000 mCPU per Airflow Web Server0.5 N/A",
    "Memory per Airflow Web Server (GiB)2 N/A",
    "Storage per Airflow Web Server (GiB)1 N/A",
    "1000 mCPU per Airflow Triggerer0.5 N/A",
    "Memory per Airflow Triggerer (GiB)1 N/A",
    "Storage per Airflow Triggerer (GiB)1 GiB N/A",
    ("Composer - PRD (Managed Service for Apache Airflow) $1,175.13"),
    "Service typeManaged Airflow (Gen 3)",
    "Airflow database storage (GiB)1 GiB $0.27",
    "Environment sizeLarge N/A",
    "Number of Airflow Schedulers1 N/A",
)

_PAGE_4: tuple[str, ...] = (
    "Average number of Airflow Workers1 N/A",
    "Number of Airflow Web Servers1 N/A",
    "Number of Airflow Triggerers1 N/A",
    "Number of Airflow DAG Processors1 $1,174.86",
    "LocationSao Paulo (southamerica-east1) N/A",
    "Highly Resilientfalse N/A",
    "Number of hours per month the environment is running730 Hours N/A",
    "1000 mCPU per Airflow Scheduler0.5 N/A",
    "Memory per Airflow Scheduler (GiB)1 N/A",
    "The amount of storage allocated to each Airflow Scheduler1 N/A",
    "1000 mCPU per Airflow DAG Processor0.5 N/A",
    "Memory per Airflow DAG Processor (GiB)1 N/A",
    "The amount of storage allocated to each Airflow DAG Processor1 N/A",
    "1000 mCPU per Airflow Worker0.5 N/A",
    "Memory per Airflow Worker (GiB)1 N/A",
    "Storage per Airflow Worker (GiB)1 N/A",
    "1000 mCPU per Airflow Web Server0.5 N/A",
    "Memory per Airflow Web Server (GiB)2 N/A",
    "Storage per Airflow Web Server (GiB)1 N/A",
    "1000 mCPU per Airflow Triggerer0.5 N/A",
    "Memory per Airflow Triggerer (GiB)1 N/A",
    "Storage per Airflow Triggerer (GiB)1 GiB N/A",
    "DATABASES $57,992.69",
    "PostgreSQL - DEV (Cloud SQL) $7,756.10",
    "Service typePostgreSQL",
    "Instance-time730 Hours $6,661.10",
    "Storage (Provisioned Amount)1000 GiB N/A",
    "Instance-time730 Hours $255.00",
    "Enable Data Cachetrue $720.00",
    "Backup size1000 GiB N/A",
    "Instance-time730 Hours $120.00",
    "RegionSao Paulo (southamerica-east1) N/A",
    "Cloud SQL EditionEnterprise Plus N/A",
    "Number of Instances1 N/A",
    "SQL instance typedb-perf-optimized-n-48, vCPUs: 48, RAM: 384 GB N/A",
    "Enable High Availability configurationfalse N/A",
    "Extended Support(Year 1 and 2)false N/A",
    "Storage TypeSSD N/A",
    "Committed use discount optionsNone N/A",
    "PostgreSQL - HML (Cloud SQL) $7,756.10",
    "Service typePostgreSQL",
    "Instance-time730 Hours $6,661.10",
    "Storage (Provisioned Amount)1000 GiB N/A",
    "Instance-time730 Hours $255.00",
    "Enable Data Cachetrue $720.00",
    "Backup size1000 GiB N/A",
    "Instance-time730 Hours $120.00",
    "RegionSao Paulo (southamerica-east1) N/A",
    "Cloud SQL EditionEnterprise Plus N/A",
    "Number of Instances1 N/A",
    "SQL instance typedb-perf-optimized-n-48, vCPUs: 48, RAM: 384 GB N/A",
    "Enable High Availability configurationfalse N/A",
    "Extended Support(Year 1 and 2)false N/A",
    "Storage TypeSSD N/A",
    "Committed use discount optionsNone N/A",
)

_PAGE_5: tuple[str, ...] = (
    "PostgreSQL - PRD (Cloud SQL) $42,480.48",
    "Service typePostgreSQL",
    "Instance-time1460 Hours $35,460.48",
    "Storage (Provisioned Amount)1000 GiB N/A",
    "Enable Data Cachetrue $5,760.00",
    "Backup size1000 GiB N/A",
    "RegionSao Paulo (southamerica-east1) N/A",
    "Cloud SQL EditionEnterprise Plus N/A",
    "Number of Instances2 N/A",
    "SQL instance typedb-perf-optimized-n-64, vCPUs: 64, RAM: 512 GB N/A",
    "Enable High Availability configurationtrue N/A",
    "Extended Support(Year 1 and 2)false N/A",
    "Storage TypeSSD N/A",
    "Committed use discount optionsNone N/A",
    "Total estimated cost $152,273.30/ mo",
    "The estimated fees provided by Google Cloud Pricing Calculator",
    "are for discussion purposes only and are not binding on Google.",
)

_PAGES: tuple[tuple[str, ...], ...] = (
    _PAGE_1,
    _PAGE_2,
    _PAGE_3,
    _PAGE_4,
    _PAGE_5,
)


def _escape_pdf_text(line: str) -> str:
    return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_sample_pricing_pdf_bytes() -> bytes:
    """Builds a deterministic 5-page PDF matching Pricing Calculator exports."""
    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"",  # Placeholder for Pages object 2.
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 "
        b"/BaseFont /Helvetica >>\nendobj\n",
    ]
    page_ids: list[int] = []

    for lines in _PAGES:
        stream_cmds = ["BT", "/F1 9 Tf", "40 760 Td", "12 TL"]
        for line in lines:
            stream_cmds.append(f"({_escape_pdf_text(line)}) Tj T*")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1")

        content_id = len(objects) + 1
        header = (
            f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n"
        ).encode("latin-1")
        objects.append(header + stream_bytes + b"\nendstream\nendobj\n")

        page_id = len(objects) + 1
        page_ids.append(page_id)
        objects.append(
            (
                f"{page_id} 0 obj\n<< /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {content_id} 0 R >>\nendobj\n"
            ).encode("latin-1")
        )

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[1] = (
        f"2 0 obj\n<< /Type /Pages /Kids [{kids}] "
        f"/Count {len(page_ids)} >>\nendobj\n"
    ).encode("latin-1")

    chunks = [b"%PDF-1.4\n"]
    offsets = [0]
    for obj in objects:
        offsets.append(sum(len(c) for c in chunks))
        chunks.append(obj)

    xref_start = sum(len(c) for c in chunks)
    xref_lines = [f"xref\n0 {len(objects) + 1}\n", "0000000000 65535 f \n"]
    for off in offsets[1:]:
        xref_lines.append(f"{off:010d} 00000 n \n")
    xref_lines.append(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_start}\n%%EOF\n"
    )
    chunks.append("".join(xref_lines).encode("latin-1"))
    return b"".join(chunks)


def write_sample_pdf(dest: Path) -> Path:
    """Writes the generated sample Pricing Calculator PDF to dest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(build_sample_pricing_pdf_bytes())
    return dest
