# Prerequisites & Environment Setup Guide

<!--
    Disabling markdownlint MD029 to provide explicit ordering to avoid
    confusing the LLM.
-->
<!-- markdownlint-disable MD029 -->
<!--
    Disabling markdownlint MD030 to allow the list overflowing to numbers
    >=10.
-->
<!-- markdownlint-disable MD030 -->

This guide details how to verify, authenticate, and configure your local
environment and `kubeconfig` before running the `generation-aware-storage-ccc`
skill.

## 1. Tool Requirements

Verify that the following CLI tools are available:

| Tool                         | Minimum Version | Verification Command               |
| :--------------------------- | :-------------- | :--------------------------------- |
| **`gcloud`**                 | `>=480.0.0`     | `gcloud version`                   |
| **`kubectl`**                | `>=1.30`        | `kubectl version --client`         |
| **`gke-gcloud-auth-plugin`** | Latest          | `gke-gcloud-auth-plugin --version` |
| **`jq`**                     | `>=1.6`         | `jq --version`                     |

## 2. Google Cloud Authentication & Project Selection

### Check Current Authentication Status

Check the currently authenticated active account:

```bash
gcloud auth list --filter=status:ACTIVE --format="value(account)"
```

Check the active Google Cloud project:

```bash
gcloud config get-value project
```

### Authenticating if Missing or Expired

If unauthenticated, authenticate with Google Cloud:

```bash
gcloud auth login
gcloud auth application-default login
```

### Setting the Active Project

If the active project is empty or incorrect, set it:

```bash
gcloud config set project <PROJECT_ID>
```

## 3. GKE Cluster Context & Kubeconfig

### Check Current Kubeconfig Context

Verify the active cluster context in `kubectl`:

```bash
kubectl config current-context
```

Verify cluster API reachability:

```bash
kubectl cluster-info
```

### Connecting to the Target GKE Cluster

If `kubectl` is not connected to the target GKE cluster, obtain credentials
using `gcloud`:

- **For regional GKE clusters (recommended):**

    ```bash
    gcloud container clusters get-credentials <CLUSTER_NAME> \
      --region <REGION> \
      --project <PROJECT_ID>
    ```

- **For zonal GKE clusters:**

    ```bash
    gcloud container clusters get-credentials <CLUSTER_NAME> \
      --zone <ZONE> \
      --project <PROJECT_ID>
    ```

### Managing Multiple Cluster Contexts

If multiple cluster contexts exist in `kubeconfig`:

```bash
# List all contexts
kubectl config get-contexts

# Switch to desired context
kubectl config use-context <CONTEXT_NAME>
```

## 4. Required IAM & RBAC Permissions

Ensure your authenticated identity has the following roles:

- **Google Cloud IAM Roles:**
    - `roles/container.developer` or `roles/container.admin`: To inspect and
      create Kubernetes resources.
    - `roles/compute.viewer`: To query regional machine families, zones, and
      Compute Engine quotas.
    - `roles/monitoring.editor` _(optional)_: To deploy the custom Cloud
      Monitoring dashboard in Step 5 (requires `monitoring.googleapis.com`
      enabled).
- **Kubernetes RBAC Permissions:**
    - Permissions to create and manage `ComputeClass` (`cloud.google.com/v1`),
      `StorageClass` (`storage.k8s.io/v1`), `VolumeAttributesClass`
      (`storage.k8s.io/v1`), and `StatefulSet` (`apps/v1`) resources.
