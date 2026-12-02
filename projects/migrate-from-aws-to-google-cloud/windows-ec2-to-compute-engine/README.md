# Migrate a Windows Server instance from Amazon EC2 to Compute Engine

This demo moves a Windows Server 2025 instance that runs an Internet Information
Services (IIS) website from Amazon Elastic Compute Cloud (Amazon EC2) to Compute
Engine without rebuilding it. It follows
[Migrate from AWS to Google Cloud: Migrate from Amazon EC2 to Compute Engine](https://cloud.google.com/architecture/migrate-amazon-ec2-to-compute-engine),
and walks through the guide's steps on a sample instance:

1.  Discover the instance and build the total cost of ownership (TCO) report
    with Migration Center.
1.  Build the Google Cloud foundation and the high-availability (HA) VPN
    connection between clouds.
1.  Replicate the instance and verify a test clone in an isolated subnet.
1.  Cut over, clean up the Windows guest, shift load balancer traffic, and
    finalize.
1.  Configure disk backups.

> [!WARNING]
>
> This demo creates billable resources in Google Cloud and Amazon Web Services
> (AWS), including a Windows Server instance with a pay-as-you-go license in
> each cloud, VPN gateways and tunnels, a load balancer, a Google Cloud Armor
> policy, Cloud NAT, disks, and replication storage. Complete
> [Clean up](#clean-up) after your session.

## Architecture

Before cut-over, a global external Application Load Balancer sends all traffic
to the EC2 instance through a hybrid network endpoint group (NEG) over HA VPN.
At cut-over, the load balancer's backend weights switch to the migrated Compute
Engine virtual machine (VM), so clients keep the same IP address.

The AWS VPC uses `10.20.0.0/16`, which the AWS side advertises to Cloud Router
over BGP. The Google Cloud subnets use `10.10.0.0/24` for the migrated VM and
`10.10.1.0/24` for isolated test clones.

```mermaid
flowchart LR
  CLIENT["Client"]
  subgraph GC["Google Cloud"]
    LB["Application Load Balancer (Cloud Armor)"]
    CE["Compute Engine (migrated VM, IIS)"]
    MIG["Migration Center and Migrate to Virtual Machines"]
  end
  subgraph AWS["AWS"]
    EC2["Amazon EC2 (Windows Server 2025, IIS)"]
  end
  CLIENT -->|"HTTPS"| LB
  LB -.->|"before cut-over: HTTP over HA VPN"| EC2
  LB -->|"after cut-over: HTTP"| CE
  MIG -.->|"AWS APIs: discovery and snapshot replication"| EC2
  MIG -->|"cut-over (after test clone)"| CE
```

The source instance runs Windows Server 2025 Datacenter, which boots with
Unified Extensible Firmware Interface (UEFI), and serves an ASP.NET 4.8 sample
site from IIS. The site content and `D:\evidence\boots.log` live on a separate
Amazon Elastic Block Store (Amazon EBS) data volume. Each boot appends a line
with the platform manufacturer, model, and firmware, so after cut-over the file
shows the EC2 boots followed by the Compute Engine boots.

After cut-over, the `scripts/post_migration.ps1` startup script removes the AWS
agents, activates Windows against Google's Windows Key Management Service (KMS)
server (`kms.windows.googlecloud.com`), syncs time with the metadata server,
and turns automatic Windows updates back on.

## Before you begin

Confirm that your Google Cloud project, AWS account, permissions, and local
tools meet these prerequisites.

### Environments

- **Google Cloud project:** Use a new project with billing enabled. The project
  serves as both the Migrate to Virtual Machines host and target project, and
  needs quota in `us-central1` for at least 2 `N4` vCPUs and 66 GB of
  `Hyperdisk Balanced`, or 2 `N2` vCPUs and 66 GB of `Balanced persistent disk`
  for the fallback.
- **AWS account:** Use a dedicated test account with quota in `us-east-2` for 2
  vCPUs of standard On-Demand instances and one public IPv4 address. The account
  must allow AWS Identity and Access Management (IAM) users with access keys,
  because Migration Center discovery and Migrate to Virtual Machines
  authenticate with them. If the account encrypts new EBS volumes with a
  customer managed default KMS key instead of `aws/ebs`, replication fails
  unless the Migrate to Virtual Machines user, `vm-demo-m2vm-us-east-2`, has
  `kms:Decrypt` and `kms:DescribeKey` on that key, and the key policy allows
  that user.

### Permissions

Grant these Google Cloud roles on the project:

- `roles/compute.admin`
- `roles/iam.serviceAccountAdmin`
- `roles/iap.tunnelResourceAccessor`
- `roles/logging.viewer`
- `roles/migrationcenter.admin`
- `roles/networkconnectivity.hubAdmin`
- `roles/orgpolicy.policyViewer`
- `roles/resourcemanager.projectIamAdmin`
- `roles/run.admin`
- `roles/secretmanager.admin`
- `roles/serviceusage.serviceUsageAdmin`
- `roles/vmmigration.admin`

If your organization enforces `compute.restrictVpnPeerIPs`, also get
`roles/orgpolicy.policyAdmin` on the organization so Terraform can add a
project-level exception for the AWS VPN endpoint IPs.

On AWS, use credentials that can create Amazon Virtual Private Cloud (Amazon
VPC) networks, EC2 instances, EBS volumes, Site-to-Site VPN connections, and IAM
users, roles, and policies, and that can run AWS Systems Manager commands. In a
dedicated test account, the `AmazonEC2FullAccess`, `IAMFullAccess`, and
`AmazonSSMFullAccess` managed policies cover these permissions.

### Tools

Use Linux or macOS with bash or zsh and install:

- [Google Cloud CLI](https://cloud.google.com/sdk/docs/install)
- [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
  version 2, with a profile that signs in to your AWS account
- [Terraform](https://developer.hashicorp.com/terraform/install) 1.12.2 or later
- `git`, `curl`, [`jq`](https://github.com/jqlang/jq), and `openssl` (1.1.1+ or
  LibreSSL 3.1.1+ for `-addext`)

You don't need Remote Desktop Protocol (RDP) access to the EC2 instance. You run
commands on it with Systems Manager.

## Set up the environment

Clone the demo directory, sign in to both clouds, enable the initial APIs, and
check organization policies.

### Authenticate and create temp/demo.env

1.  Clone the demo directory from the repository and enter it:

    ```bash
    git clone --filter=blob:none --no-checkout https://github.com/GoogleCloudPlatform/cloud-solutions.git
    cd cloud-solutions
    git sparse-checkout set --cone projects/migrate-from-aws-to-google-cloud/windows-ec2-to-compute-engine
    git checkout
    cd projects/migrate-from-aws-to-google-cloud/windows-ec2-to-compute-engine
    ```

1.  Set your Google Cloud project ID and AWS CLI profile:

    ```bash
    GOOGLE_CLOUD_PROJECT_ID="YOUR_GOOGLE_CLOUD_PROJECT_ID"
    AWS_PROFILE="YOUR_AWS_PROFILE"
    ```

    Replace `YOUR_GOOGLE_CLOUD_PROJECT_ID` with your Google Cloud project ID
    (not the project name or number) and `YOUR_AWS_PROFILE` with the AWS CLI
    profile for your AWS account. Run `aws configure list-profiles` to see your
    configured profiles, or see
    [Configuration and credential file settings in the AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-files.html)
    to create one.

1.  Authenticate to Google Cloud and set Application Default Credentials (ADC)
    with your project as the quota project:

    ```bash
    gcloud auth login
    gcloud config set project "${GOOGLE_CLOUD_PROJECT_ID}"
    gcloud auth application-default login
    gcloud auth application-default set-quota-project "${GOOGLE_CLOUD_PROJECT_ID}"
    ```

1.  Confirm that the AWS CLI profile signs in to your AWS account:

    ```bash
    aws sts get-caller-identity --profile "${AWS_PROFILE}"
    ```

    If the profile uses IAM Identity Center, run
    `aws sso login --profile "${AWS_PROFILE}"` first. If your account requires
    multi-factor authentication (MFA), point the profile at temporary
    credentials from `aws sts get-session-token`.

1.  Create and source `temp/demo.env` once. Later steps append `TF_VAR_*`
    Terraform inputs and `LB_IP` to it, and `temp/demo.env` reads the
    `cross_cloud` Terraform input from `temp/cross_cloud.json`:

    ```bash
    mkdir -p temp && chmod 700 temp
    cat > temp/demo.env <<EOF
    unset LB_IP TF_VAR_cross_cloud TF_VAR_gce_weight TF_VAR_ha_vpn_interface_ips TF_VAR_migrated_instance_name TF_VAR_operator_member TF_VAR_ssl_certificate_name TF_VAR_vpn_peer_policy_enforced
    export GOOGLE_CLOUD_PROJECT_ID="${GOOGLE_CLOUD_PROJECT_ID}"
    export REGION="us-central1"
    export ZONE="us-central1-a"
    export AWS_PROFILE="${AWS_PROFILE}"
    export AWS_REGION="us-east-2"
    export AWS_ACCOUNT_ID="$(aws sts get-caller-identity --profile "${AWS_PROFILE}" --query Account --output text)"
    export AWS_PAGER=""
    export TF_VAR_project_id="${GOOGLE_CLOUD_PROJECT_ID}"
    export TF_VAR_region="us-central1"
    export TF_VAR_zone="us-central1-a"
    export TF_VAR_aws_region="us-east-2"
    if [ -f "${PWD}/temp/cross_cloud.json" ]; then export TF_VAR_cross_cloud="\$(jq -c . "${PWD}/temp/cross_cloud.json")"; fi
    EOF
    chmod 600 temp/demo.env
    source temp/demo.env
    ```

### Enable APIs and check prerequisites

1.  Enable the APIs required before Terraform runs:

    ```bash
    gcloud services enable \
      cloudresourcemanager.googleapis.com \
      compute.googleapis.com \
      cloudquotas.googleapis.com \
      orgpolicy.googleapis.com \
      migrationcenter.googleapis.com \
      --project="${GOOGLE_CLOUD_PROJECT_ID}"
    ```

1.  Check whether your organization enforces `compute.restrictVpnPeerIPs`, and
    save the result to `temp/demo.env`:

    ```bash
    VPN_PEER_POLICY_ENFORCED="$(gcloud org-policies describe compute.restrictVpnPeerIPs --effective --project="${GOOGLE_CLOUD_PROJECT_ID}" --billing-project="${GOOGLE_CLOUD_PROJECT_ID}" --format=json | jq '[.spec.rules // [] | .[] | select(.allowAll != true)] | length > 0')"
    if [ "${VPN_PEER_POLICY_ENFORCED}" = "true" ] || [ "${VPN_PEER_POLICY_ENFORCED}" = "false" ]; then
      echo "export TF_VAR_vpn_peer_policy_enforced=${VPN_PEER_POLICY_ENFORCED}" >> temp/demo.env
      source temp/demo.env
      echo "TF_VAR_vpn_peer_policy_enforced=${TF_VAR_vpn_peer_policy_enforced}"
    else
      echo "The lookup failed. Fix the error, and run this step again."
    fi
    ```

## Deploy the AWS source environment

Provision the VPC, the Windows Server 2025 instance and its data volume, IAM
users for discovery and migration, and the virtual private gateway.

1.  Append a VPN pre-shared key to `temp/demo.env`. AWS requires 8 to 64
    letters, digits, periods, or underscores that don't start with `0`, so the
    key starts with `psk_`. The `grep` check preserves an existing pre-shared
    key across re-runs, and both local Terraform states also store the key:

    ```bash
    grep -q '^export TF_VAR_vpn_shared_key=' temp/demo.env || echo "export TF_VAR_vpn_shared_key=\"psk_$(openssl rand -hex 16)\"" >> temp/demo.env
    source temp/demo.env
    ```

1.  Initialize and apply `terraform/aws`, and save the values that the Google
    Cloud configuration needs to `temp/cross_cloud.json`:

    ```bash
    terraform -chdir=terraform/aws init
    terraform -chdir=terraform/aws apply -auto-approve
    terraform -chdir=terraform/aws output -json cross_cloud > temp/cross_cloud.json
    source temp/demo.env
    ```

    The apply takes about 5 minutes. Windows first-boot setup, which installs
    IIS and the sample site, continues for about 10 more minutes.

1.  Verify the site's `/healthz` endpoint and boot log on the EC2 instance
    through Systems Manager Run Command. The loop retries until Windows finishes
    first-boot setup:

    ```bash
    INSTANCE_ID="$(terraform -chdir=terraform/aws output -raw instance_id)"
    until
      COMMAND_ID="$(aws ssm send-command \
        --instance-ids "${INSTANCE_ID}" \
        --document-name "AWS-RunPowerShellScript" \
        --parameters 'commands=["Invoke-RestMethod -Uri http://localhost/healthz","Get-Content -Path D:/evidence/boots.log"]' \
        --query "Command.CommandId" \
        --output text 2>/dev/null)" &&
      sleep 15 &&
      OUTPUT="$(aws ssm get-command-invocation \
        --command-id "${COMMAND_ID}" \
        --instance-id "${INSTANCE_ID}" \
        --query "StandardOutputContent" \
        --output text)" &&
      grep -q '^Healthy' <<<"${OUTPUT}"
    do
      echo "Waiting for Windows first-boot setup..."
      sleep 30
    done
    printf '%s\n' "${OUTPUT}"
    ```

    Confirm that the output shows `Healthy` and a boot line with
    `manufacturer="Amazon EC2"` and `firmware=UEFI`.

## Build the Google Cloud foundation

Enable the remaining APIs and deploy the Google Cloud networking, IAM, discovery
secret, HA VPN, and load balancer IP defined in `terraform/gcp`. Both subnets
use Private Google Access, so VMs without external IP addresses can activate
Windows.

1.  Save your IAM principal to `temp/demo.env` and apply `terraform/gcp`:

    ```bash
    ACCOUNT="${CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT:-$(gcloud config get-value account)}"
    MEMBER_PREFIX="user"
    if [[ "${ACCOUNT}" == *.gserviceaccount.com ]]; then MEMBER_PREFIX="serviceAccount"; fi
    printf "export TF_VAR_operator_member='%s:%s'\n" "${MEMBER_PREFIX}" "${ACCOUNT}" >> temp/demo.env
    source temp/demo.env
    terraform -chdir=terraform/gcp init
    terraform -chdir=terraform/gcp apply -auto-approve
    ```

    The apply prints deprecation warnings from the pinned Cloud Foundation
    Fabric modules, such as `enable_logging` and `md5_authentication_keys`.
    They don't affect the resources that Terraform creates, so you can ignore
    them.

1.  Save the load balancer IP to `temp/demo.env`:

    ```bash
    echo "export LB_IP=\"$(terraform -chdir=terraform/gcp output -raw lb_ip)\"" >> temp/demo.env
    source temp/demo.env
    ```

## Assess the instance with Migration Center

Discover the EC2 instance directly through the AWS API, generate primary (`N4`)
and fallback (`N2`) TCO reports, and define a capacity fallback order.

1.  In the Google Cloud console, go to the
    [Migration Center](https://console.cloud.google.com/migration/overview)
    page and activate Migration Center:

    1.  If prompted, click **Enable APIs**.
    1.  In the **Region** list, select `us-central1`. You can't change the
        region later.
    1.  If prompted for an **Expert Request number**, click **Skip** or enter
        `DEMO` for all required fields.
    1.  To accept the default migration preferences, click **Next**.
    1.  Click **Continue**.

1.  Create an access key for the read-only discovery user, and store the secret
    access key in Secret Manager without writing it to disk:

    ```bash
    DISCOVERY_USER="$(terraform -chdir=terraform/aws output -raw discovery_user_name)"
    read -r DISCOVERY_ACCESS_KEY_ID DISCOVERY_SECRET_ACCESS_KEY < <(aws iam create-access-key \
      --user-name "${DISCOVERY_USER}" \
      --query "AccessKey.[AccessKeyId, SecretAccessKey]" \
      --output text)
    printf '%s' "${DISCOVERY_SECRET_ACCESS_KEY}" |
      gcloud secrets versions add "$(terraform -chdir=terraform/gcp output -raw discovery_secret_id)" \
        --data-file=- \
        --project="${GOOGLE_CLOUD_PROJECT_ID}"
    unset DISCOVERY_SECRET_ACCESS_KEY
    echo "Access key ID: ${DISCOVERY_ACCESS_KEY_ID}"
    ```

1.  Go to **Data import**, click **Add data** > **Direct AWS discovery**, enter
    these values, and click **Start AWS discovery**:

    | Field                  | Value                                                    |
    | ---------------------- | -------------------------------------------------------- |
    | **AWS account ID**     | Printed `Access key ID`                                  |
    | **AWS account secret** | `vm-demo-aws-discovery`                                  |
    | **AWS region**         | `us-east-2`                                              |
    | **Service account**    | `vm-demo-discovery` (**Migration Center AWS discovery**) |

    In **AWS account ID**, enter the access key ID, not your 12-digit AWS
    account ID. **AWS account secret** is the Secret Manager secret that holds
    the secret access key.

1.  Migration Center runs the discovery as a Cloud Run job. In the Google Cloud
    console, go to [Cloud Run jobs](https://console.cloud.google.com/run/jobs)
    and wait for the job's execution to succeed. Then go to
    **Migration Center** > **Assets**, click **Refresh**, and confirm that
    `vm-demo-vm` appears with a Windows Server 2025 operating system.

1.  Delete the discovery access key and the secret version, which you don't need
    after the discovery:

    ```bash
    aws iam delete-access-key --user-name "${DISCOVERY_USER}" --access-key-id "${DISCOVERY_ACCESS_KEY_ID}"
    for VERSION in $(gcloud secrets versions list "vm-demo-aws-discovery" --filter="state=ENABLED" --format="value(name.basename())" --project="${GOOGLE_CLOUD_PROJECT_ID}"); do
      gcloud secrets versions destroy "${VERSION}" --secret="vm-demo-aws-discovery" --project="${GOOGLE_CLOUD_PROJECT_ID}" --quiet
    done
    ```

1.  In **Migration Center** > **Migration preferences**, create two preference
    sets so the TCO assessment prices both your primary target (`N4`) and an
    in-zone capacity fallback (`N2`), clearing any preselected series or disk
    types. Multi-tenant VMs support only pay-as-you-go Windows Server licenses,
    so both reports include the Windows license cost:

    | Setting                                   | Primary (`N4`)                               | Fallback (`N2`)                              |
    | ----------------------------------------- | -------------------------------------------- | -------------------------------------------- |
    | **Name**                                  | `vm-demo-n4`                                 | `vm-demo-n2`                                 |
    | **Region**                                | `us-central1`                                | `us-central1`                                |
    | **Servers**                               | **Google Compute Engine** (**Multi-tenant**) | **Google Compute Engine** (**Multi-tenant**) |
    | **Machine series**                        | **N4** only                                  | **N2** only                                  |
    | **Storage configuration** > **Disk type** | **Hyperdisk Balanced** only                  | **Balanced persistent disk** only            |

1.  Group the discovered instance:

    1.  Go to **Groups** (under **Discovery**) and click **Create group**.
    1.  Enter `vm-demo-group` for **Name** and click **Next**.
    1.  Select `vm-demo-vm` and click **Create**.

1.  Generate the primary and fallback TCO reports:

    1.  Go to **Create reports** and click **TCO and detailed pricing reports**.
    1.  Enter `vm-demo-tco` for **Name** and click **Next**.
    1.  Select `vm-demo-group` and click **Next**.
    1.  In **Select migration preferences**, select `vm-demo-n4` and
        `vm-demo-n2`.
    1.  Click **Generate report**.
    1.  On **Reports**, open each report to review the `N4` and `N2` cost
        summary, including the Windows Server license. To view the per-VM
        `n4-standard-2` and `n2-standard-2` recommendations, click **Export
        report > Export detailed pricing report to CSV/Google Sheets**.

## Connect the clouds and deploy the load balancer

This section connects the Google Cloud network to AWS over HA VPN with Border
Gateway Protocol (BGP), and fronts the EC2 instance with a global external
Application Load Balancer so clients keep the same IP address across cut-over.
Because each cloud needs the other's VPN endpoint IP addresses, your
organization might need a policy exception for the AWS endpoints before you
create tunnels, and the TLS certificate needs the reserved load balancer IP,
connect the clouds in three steps.

### Create the AWS VPN connections

Pass Google Cloud's HA VPN interface IP addresses to `terraform/aws` to create
two customer gateways and two Site-to-Site VPN connections with two tunnels
each, and save the four tunnels to `temp/cross_cloud.json`:

```bash
printf "export TF_VAR_ha_vpn_interface_ips='%s'\n" \
  "$(terraform -chdir=terraform/gcp output -json ha_vpn_interface_ips | jq -c .)" >> temp/demo.env
source temp/demo.env
terraform -chdir=terraform/aws apply -auto-approve
terraform -chdir=terraform/aws output -json cross_cloud > temp/cross_cloud.json
source temp/demo.env
jq -r '.aws_vpn_tunnels[].outside_ip' temp/cross_cloud.json
```

Creating the VPN connections takes about 5 minutes. The last command prints the
four AWS tunnel endpoint IP addresses.

### Allow the AWS VPN endpoints

Apply `terraform/gcp` with the four tunnels. If your organization enforces
`compute.restrictVpnPeerIPs`, the apply adds a project-level exception for the
four AWS endpoint IPs. Otherwise, it changes nothing:

```bash
terraform -chdir=terraform/gcp apply -auto-approve
```

### Deploy the VPN tunnels and load balancer

Create the four Google Cloud VPN tunnels, BGP sessions, Network Connectivity
Center hub and spoke, hybrid NEG pointing to the EC2 instance, and global
external Application Load Balancer with Google Cloud Armor (100% weight to AWS,
0% to Compute Engine).

1.  Create a 30-day self-signed SSL certificate for `${LB_IP}`, unless a
    matching `temp/lb.crt` exists already, and upload it:

    ```bash
    (test -f temp/lb.key && openssl x509 -in temp/lb.crt -noout -text 2>/dev/null | sed 's/^ *//' | grep -Fxq "IP Address:${LB_IP}") || \
      openssl req -x509 -newkey rsa:2048 -sha256 -nodes \
        -days 30 \
        -subj "/CN=${LB_IP}" \
        -addext "subjectAltName=IP:${LB_IP}" \
        -keyout temp/lb.key \
        -out temp/lb.crt
    chmod 600 temp/lb.key
    gcloud compute ssl-certificates create "vm-demo-lb-cert" \
      --certificate=temp/lb.crt \
      --private-key=temp/lb.key \
      --global \
      --project="${GOOGLE_CLOUD_PROJECT_ID}"
    ```

    If you run this step again, the `create` command fails with an `already
    exists` error, which is safe to ignore.

1.  Set `ssl_certificate_name` and apply `terraform/gcp`:

    ```bash
    echo 'export TF_VAR_ssl_certificate_name="vm-demo-lb-cert"' >> temp/demo.env
    source temp/demo.env
    terraform -chdir=terraform/gcp apply -auto-approve
    ```

    If the apply fails with a VPN peer organization policy error, wait up to 15
    minutes for the policy exception from the previous step to take effect, and
    run `apply` again.

1.  Verify that all four VPN tunnels are `ESTABLISHED`, BGP sessions are
    `UP Established` (learning `10.20.0.0/16`), AWS reports the tunnels as `UP`,
    and the load balancer serves `x-served-by: aws`:

    ```bash
    for tunnel in $(terraform -chdir=terraform/gcp output -json vpn_tunnel_names | jq -r '.[]'); do
      gcloud compute vpn-tunnels describe "${tunnel}" \
        --region="${REGION}" \
        --project="${GOOGLE_CLOUD_PROJECT_ID}" \
        --format="value(name,status)"
    done
    gcloud compute routers get-status "$(terraform -chdir=terraform/gcp output -raw router_name)" \
      --region="${REGION}" \
      --project="${GOOGLE_CLOUD_PROJECT_ID}" \
      --format=json |
      jq -r '(.result.bgpPeerStatus[] | "\(.name) \(.status) \(.state)"), (.result.bestRoutesForRouter[]?.destRange)'
    aws ec2 describe-vpn-connections \
      --filters "Name=tag:demo,Values=vm-demo" \
      --query "VpnConnections[].VgwTelemetry[].[OutsideIpAddress, Status]" \
      --output text
    until HEADERS="$(curl --silent --show-error --fail --max-time 10 --cacert temp/lb.crt --output /dev/null --dump-header - "https://${LB_IP}/healthz")" && grep -i '^x-served-by' <<<"${HEADERS}"; do sleep 15; done
    ```

    The `until` loop prints transient `curl` errors, such as `Broken pipe` or
    `404`, every 15 seconds until the load balancer finishes propagating, which
    can take a few minutes. The load balancer adds the `X-Served-By` response
    header with the label of the backend service it routed the request to (`aws`
    or `gce`).

### Run the request loop

Open a second terminal in the `windows-ec2-to-compute-engine` directory, source
`temp/demo.env`, and poll `https://${LB_IP}/` once per second to watch traffic
and errors across cut-over:

```bash
source temp/demo.env
while true; do
  printf '%s ' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  curl --silent --output /dev/null --dump-header - --write-out '%{http_code}' --max-time 2 --cacert temp/lb.crt "https://${LB_IP}/" \
    | awk 'tolower($1)=="x-served-by:"{gsub(/\r/,"",$2);h=$2} /^[0-9][0-9][0-9]$/{code=$1} END{print (code!=""?code:"err"),(h!=""?h:"-")}'
  sleep 1
done
```

Before cut-over, the lines show `200 aws`. An occasional failed line, or a burst
of failures shorter than a minute, can appear. During cut-over, lines show
`000 -` or `503 aws`/`503 gce` until the migrated VM passes its health check and
switches to `200 gce`. Leave this loop running, and return to your first
terminal for the remaining steps.

## Migrate the instance

Use
[Migrate to Virtual Machines](https://console.cloud.google.com/compute/mfce/sources)
to replicate `vm-demo-vm`, verify a test clone in `vm-demo-test`, cut over to
Compute Engine, and shift load balancer traffic.

### Create the AWS source

Create a source to connect Migrate to Virtual Machines to your AWS account.

1.  Create an access key for the Migrate to Virtual Machines user and print the
    source details (avoid recording or screen-sharing your terminal while the
    secret access key is visible):

    ```bash
    M2VM_USER="$(terraform -chdir=terraform/aws output -raw m2vm_user_name)"
    read -r M2VM_ACCESS_KEY_ID M2VM_SECRET_ACCESS_KEY < <(aws iam create-access-key \
      --user-name "${M2VM_USER}" \
      --query "AccessKey.[AccessKeyId, SecretAccessKey]" \
      --output text)
    printf '%s\n' \
      "Name: vm-demo-aws" \
      "Google Cloud region: ${REGION}" \
      "AWS region: ${AWS_REGION}" \
      "Access key ID: ${M2VM_ACCESS_KEY_ID}" \
      "Secret access key: ${M2VM_SECRET_ACCESS_KEY}"
    ```

1.  Go to **Migrate to Virtual Machines** > **Sources**, click **Add source** >
    **Add AWS source**, enter these details, and click **Create**:

    | Field                                 | Value                                                                         |
    | ------------------------------------- | ----------------------------------------------------------------------------- |
    | **Name**                              | `vm-demo-aws`                                                                 |
    | **Google Cloud region**               | `us-central1`                                                                 |
    | **AWS region**                        | `us-east-2`                                                                   |
    | **Access key ID**                     | Printed `Access key ID`                                                       |
    | **Secret access key**                 | Printed `Secret access key`                                                   |
    | **Filter inventory by tags**          | `demo` = `vm-demo` (limits inventory to the demo instance)                    |
    | **User tags for migration resources** | `demo` = `vm-demo` (lets `scripts/cleanup.sh` find replication EBS snapshots) |

1.  Wait up to 15 minutes for the source **Status** to become **Active**, then
    clear the secret access key from your terminal:

    ```bash
    unset M2VM_SECRET_ACCESS_KEY
    ```

### Start replication

Onboard `vm-demo-vm` and replicate its volumes to Google Cloud. Migrate to
Virtual Machines takes EBS snapshots and reads them through the EBS direct APIs,
so replication doesn't use the VPN.

1.  On the **Sources** tab, select `vm-demo-vm`, click **Add migrations** > **VM
    migration**, and click **Confirm**.

1.  Click the **Migrate VMs** tab, select `vm-demo-vm`, and click
    **Migration** > **Start replication**.

1.  Wait for the first sync to finish and **Replication status** to reach
    **Active (Idle)**. The first sync copies the used blocks of both volumes,
    which typically takes 20 to 40 minutes.

### Edit target details

Configure the Compute Engine instance settings, starting with the isolated test
clone.

1.  On the **Migrate VMs** tab, select `vm-demo-vm` and click **Edit target
    details**.

1.  In **Target details**, configure the tabs in order (selecting **Project**
    and **Zone** in **General** unlocks the fields on the remaining tabs):

    1.  **General**:
        - **Instance name**: `vm-demo-clone`
        - **Project**: Select your project (`${GOOGLE_CLOUD_PROJECT_ID}`)
        - **Zone**: `us-central1-a`

    1.  **Machine configuration**:
        - **Machine type series**: `n4`
        - **Machine type**: `n4-standard-2`
        - Under **Management**:
            - **On host maintenance**: `Migrate VM instance`
            - **Automatic restart**: `On`

    1.  **Networking**:
        - Under **Network interfaces**:
            - **Network**: `vm-demo-vpc`
            - **Subnetwork**: `vm-demo-test`
            - **External IP**: `None`
            - **Internal IP**: `Ephemeral (Automatic)`
        - Under **Network configuration**, click **Add network tag** twice to
          add `migrated-app` and `test-clone`.

    1.  **Additional configuration**:
        - Under **Configuration**:
            - **Service account**:
              `vm-demo-vm@${GOOGLE_CLOUD_PROJECT_ID}.iam.gserviceaccount.com`
              (**Migrated VM**)
            - **Disk type**: `Hyperdisk Balanced`
            - Under **Encryption**, turn on:
              - **Secure boot**
              - **vTPM**
              - **Integrity monitoring** (available after enabling **vTPM**)

    1.  Leave **Sole tenancy** and **Replication policy** at their defaults.

1.  Click **Save**.

> [!NOTE]
>
> If `us-central1-a` has no `N4` capacity, edit target details to select `N2`
> for **Machine type series**, `n2-standard-2` for **Machine type**, and
> `Balanced persistent disk` for **Disk type**.

### Add the post-migration startup script

Set `scripts/post_migration.ps1` as a project-wide Windows startup script.
Compute Engine runs it at each boot of the test clone and the migrated VM, so
you test your post-migration steps on the clone before cut-over:

```bash
gcloud compute project-info add-metadata \
  --metadata-from-file=windows-startup-script-ps1=scripts/post_migration.ps1 \
  --project="${GOOGLE_CLOUD_PROJECT_ID}"
```

### Test a clone

Verify a test clone in the isolated `vm-demo-test` subnet before cutting over
live traffic. A firewall rule blocks the clone's traffic to the AWS VPC, and the
test subnet has no Cloud NAT, but Private Google Access lets the clone reach
`kms.windows.googlecloud.com`.

1.  On the **Migrate VMs** tab, select `vm-demo-vm`, click **Cut-over and
    Test-clone**, and select **Test-Clone**.

1.  Review the details and confirm to start the test clone.

1.  On the **Migrate VMs** tab, monitor the **Test-Clone/Cut-Over status**
    column for `vm-demo-vm` until it changes to `Clone completed` (for example,
    `Clone completed 3 minutes ago`).

1.  Read the startup script's output from serial port 1. The first boot takes
    several minutes, because Windows sets up the Compute Engine drivers and
    guest environment:

    ```bash
    until OUTPUT="$(gcloud compute instances get-serial-port-output "vm-demo-clone" \
        --zone="${ZONE}" \
        --project="${GOOGLE_CLOUD_PROJECT_ID}" \
        --port=1 2>/dev/null | grep 'post-migration:')" &&
      grep -q 'post-migration: done' <<<"${OUTPUT}"; do
      echo "Waiting for the post-migration script..."
      sleep 30
    done
    printf '%s\n' "${OUTPUT}"
    ```

    Confirm that the output shows the following:
    - `Uninstalled Amazon EC2Launch.` and `Uninstalled Amazon SSM Agent.`
    - `Windows license status: 1`, the status code for Licensed
    - `Time source: metadata.google.internal`
    - Boot log lines with `manufacturer="Amazon EC2"` followed by a line with
      `manufacturer="Google"` and `firmware=UEFI`
    - `Sample site /healthz: Healthy` and `post-migration: done`

    If activation fails with `0xC004F074`, wait several minutes, reset
    `vm-demo-clone`, wait two minutes, and check the serial log with
    `grep 'post-migration:' | tail -n 15` instead of the `until` loop (which
    matches the prior failed line). If it persists, check Private Google Access,
    routing, and TCP port `1688` to `kms.windows.googlecloud.com`.

1.  Check the site over an Identity-Aware Proxy (IAP) TCP tunnel to port 80:

    ```bash
    gcloud compute start-iap-tunnel "vm-demo-clone" 80 \
      --local-host-port=localhost:18080 \
      --zone="${ZONE}" \
      --project="${GOOGLE_CLOUD_PROJECT_ID}" > temp/iap-tunnel.log 2>&1 &
    TUNNEL_PID=$!
    sleep 10
    if kill -0 "${TUNNEL_PID}" 2>/dev/null; then
      curl --silent --show-error --fail http://localhost:18080/healthz ||
        cat temp/iap-tunnel.log
      echo
      kill "${TUNNEL_PID}"
    else
      cat temp/iap-tunnel.log
    fi
    ```

    Confirm that the output shows `Healthy`. If `curl` fails, check
    `temp/iap-tunnel.log`. The tunnel can take longer than 10 seconds to start
    the first time, so run the step again. Also make sure that no other process
    listens on local port `18080`.

1.  Delete the test clone and its disks before cut-over so it doesn't consume
    quota:

    ```bash
    gcloud compute instances delete "vm-demo-clone" \
      --zone="${ZONE}" \
      --project="${GOOGLE_CLOUD_PROJECT_ID}" \
      --delete-disks=all \
      --quiet
    ```

### Cut over

Update target details for production, stop the source instance, run the final
sync, and create the Compute Engine instance.

1.  On the **Migrate VMs** tab, select `vm-demo-vm`, click **Edit target
    details**, update these three settings for production, and click **Save**:
    - **General** > **Instance name**: `vm-demo-app`
    - **Networking** > **Subnetwork**: `vm-demo-prod`
    - **Networking** > **Network tags**: Remove `test-clone` (keep
      `migrated-app`)

1.  Confirm that **Replication status** shows **Active (Idle)** and the request
    loop prints `200 aws`.

1.  Select `vm-demo-vm`, click **Cut-over and Test-clone**, and select
    **Cut-Over**.

1.  Review the details and confirm to start the cut-over. Migrate to Virtual
    Machines stops the EC2 instance, so the request loop shows errors until you
    shift traffic to Compute Engine.

1.  Wait until the **Test-Clone/Cut-Over status** column for `vm-demo-vm` on the
    **Migrate VMs** tab changes to `Cut-Over completed` (for example,
    `Cut-Over completed 5 minutes ago`). On `N4` with `Hyperdisk Balanced`,
    cut-over takes about 15 to 35 minutes. Wait from your terminal until
    `vm-demo-app` reaches `RUNNING`:

    ```bash
    until STATUS="$(gcloud compute instances describe "vm-demo-app" \
        --zone="${ZONE}" \
        --project="${GOOGLE_CLOUD_PROJECT_ID}" \
        --format="value(status)" 2>/dev/null)" && [[ "${STATUS}" == "RUNNING" ]]; do
      echo "Waiting for vm-demo-app to start..."
      sleep 30
    done
    printf '%s\n' "${STATUS}"
    ```

    Confirm that the output shows `RUNNING`. If the loop runs past 35 minutes,
    check the console for a cut-over error.

### Configure load balancing

Attach the migrated Compute Engine VM to the load balancer and verify the
cut-over.

1.  Attach `vm-demo-app` to the `gce` instance group and shift 100% of load
    balancer traffic from AWS to Compute Engine:

    ```bash
    cat >> temp/demo.env <<'EOF'
    export TF_VAR_migrated_instance_name="vm-demo-app"
    export TF_VAR_gce_weight=100
    EOF
    source temp/demo.env
    terraform -chdir=terraform/gcp apply -auto-approve
    ```

    The request loop can alternate between `503 gce` and `200 gce` for a few
    minutes while URL map weights and backend health propagate across global
    load balancer proxies. Confirm that the loop settles on `200 gce`.

1.  Confirm that the EC2 instance stopped, and read the startup script's output
    on `vm-demo-app`:

    ```bash
    aws ec2 describe-instances \
      --instance-ids "$(terraform -chdir=terraform/aws output -raw instance_id)" \
      --query "Reservations[0].Instances[0].State.Name" \
      --output text

    until OUTPUT="$(gcloud compute instances get-serial-port-output "vm-demo-app" \
        --zone="${ZONE}" \
        --project="${GOOGLE_CLOUD_PROJECT_ID}" \
        --port=1 2>/dev/null | grep 'post-migration:')" &&
      grep -q 'post-migration: done' <<<"${OUTPUT}"; do
      echo "Waiting for the post-migration script..."
      sleep 30
    done
    printf '%s\n' "${OUTPUT}"
    ```

    Confirm that the instance state is `stopped`, and that the output shows the
    same results as on the test clone. The boot log shows the EC2 boots followed
    by the `vm-demo-app` boots, without the test clone's boot, because the clone
    used its own copy of the disks.

### Finalize the migration

Finalize the migration to delete replication storage and stop replication
billing. Before you finalize, replication data remains intact, so you can
[roll back from cut-over](https://cloud.google.com/migrate/virtual-machines/docs/5.0/migrate/migrating-vms#rollback_from_cut-over)
by starting the EC2 instance, appending `export TF_VAR_gce_weight=0` to
`temp/demo.env` and sourcing it, applying `terraform/gcp`, and resuming
replication. Append the setting rather than only exporting it, so a later
`source temp/demo.env` doesn't set the weight back to `100`.

1.  In the Google Cloud console, return to **Migrate to Virtual Machines** and
    select the **Migrate VMs** tab.

1.  In the migrations table, select `vm-demo-vm`, click **Migration** >
    **Finalize replication**, and confirm when prompted.

1.  Wait for the status of `vm-demo-vm` to change to **Finalized**.

1.  Remove the project-wide startup script, so new VMs in the project don't run
    it:

    ```bash
    gcloud compute project-info remove-metadata \
      --keys=windows-startup-script-ps1 \
      --project="${GOOGLE_CLOUD_PROJECT_ID}"
    ```

## Configure backups

Protect the migrated VM's disks with a daily snapshot schedule that keeps
snapshots for 7 days:

```bash
gcloud compute resource-policies create snapshot-schedule "vm-demo-daily" \
  --region="${REGION}" \
  --daily-schedule \
  --start-time=04:00 \
  --max-retention-days=7 \
  --project="${GOOGLE_CLOUD_PROJECT_ID}"
for disk in $(gcloud compute instances describe "vm-demo-app" --zone="${ZONE}" --project="${GOOGLE_CLOUD_PROJECT_ID}" --format=json | jq -r '.disks[].source | split("/") | last'); do
  gcloud compute disks add-resource-policies "${disk}" \
    --resource-policies="vm-demo-daily" \
    --zone="${ZONE}" \
    --project="${GOOGLE_CLOUD_PROJECT_ID}"
done
```

## Clean up

Remove all the resources that you created in this demo:

1.  Stop the request loop with `Ctrl-C`, and return to the
    `windows-ec2-to-compute-engine` directory.

1.  Run the cleanup script to delete the Google Cloud and AWS resources created
    in this demo:

    ```bash
    ./scripts/cleanup.sh
    ```

    The script deletes the following, in order:
    - The `vm-demo-app` and `vm-demo-clone` VMs and the project-wide startup
      script
    - The Migrate to Virtual Machines migration and AWS source
    - The Migration Center discovery job
    - The access keys of both AWS IAM users
    - The `terraform/gcp` resources, the SSL certificate, and the snapshot
      schedule and its snapshots
    - The EBS snapshots from replication and the `terraform/aws` resources

    If the script fails partway, fix the error and run it again. It skips
    resources that no longer exist.

1.  After the cleanup script succeeds, delete the local state and secrets,
    including the VPN pre-shared key and the TLS private key:

    ```bash
    rm -f temp/demo.env temp/cross_cloud.json temp/lb.crt temp/lb.key temp/iap-tunnel.log
    rmdir temp 2>/dev/null || true
    find terraform/aws terraform/gcp -maxdepth 1 -type f -name 'terraform.tfstate*' -delete
    ```

1.  Optional: in Migration Center, delete the `vm-demo-tco` reports,
    `vm-demo-group`, `vm-demo-n4`, `vm-demo-n2`, and the imported asset.

## What's next

- To move deployment artifacts such as installers, packages, and images to
  Google Cloud, see
  [Refactor deployment and operational processes](https://cloud.google.com/architecture/migrate-amazon-ec2-to-compute-engine#refactor_deployment_and_operational_processes).
- Learn how to
  [create an AWS source](https://cloud.google.com/migrate/virtual-machines/docs/5.0/migrate/create-an-aws-source)
  for Migrate to Virtual Machines.
- Learn how to
  [directly import asset inventory data from AWS](https://cloud.google.com/migration-center/docs/aws-import-data)
  into Migration Center.
