# Application GitOps

The first run validates a sample without a Kubernetes cluster or registry credentials. Choose **Actions → Preview local and cloud releases → Run workflow** on `main`. Download the **gitops-preview** artifact.

The workflow runs the [pinned modernization tools](https://github.com/BrettOJ/application-modernization/tree/49af3314a9f8c210d4e8c1d0c54db36c86826fa2) on the public sample. It renders the local Helm chart, copies the same chart and image digest into the cloud preview, then renders with cloud settings. It checks the chart files and release records are byte-identical across targets. All generated files stay in the runner and the preview artifact. **Never apply the preview**. Its image points at `example.invalid`.

| Target | Flux watches | Chart and record | Preview replicas |
| --- | --- | --- | ---: |
| Local | `./clusters/local/apps` | `artifacts/local/<app>/` | 1 |
| Cloud | `./clusters/cloud/apps` | `artifacts/cloud/<app>/` | 2 |

Open `local-rendered.yaml`, `cloud-rendered.yaml` and both `clusters/<target>/apps/sample-orders.yaml` files in the artifact. The example uses port 8080 and an HTTP readiness check on `/ready`. The sample image targets Linux AMD64 and ARM64. The local chart references a read-only pull secret named `registry-read`. The cloud preview keeps its own settings.

Follow the [Jetson connection guide](docs/jetson.md) to check a context and prepare a suspended local sync. The workflow tests this setup with simulated Kubernetes responses.

## Before the first real deployment

1. **Make this repository private** before committing internal deployment metadata. Protect the default branch and require review for workflow, release and infrastructure changes. Keep publishing disabled while onboarding.
2. Select one stateless application. Copy the two sample settings files to `settings/local/<app>.json` and `settings/cloud/<app>.json`. The file name must match the application's `name` in `modernize.json`. Each setting is read when generating that release.
3. Keep `sourceName` set to `application-gitops` and `sourceNamespace` set to `flux-system` if you use these bootstrap examples. The generator otherwise defaults to the Git source named `flux-system`, which may already track another repository. The chart path must resolve in this repository. Confirm both settings before merging a release.
4. Configure the [application workflow and registry](https://github.com/BrettOJ/application-modernization/blob/49af3314a9f8c210d4e8c1d0c54db36c86826fa2/docs/operations.md) in the **application repository**. Set its `GITOPS_REPOSITORY` variable to `BrettOJ/application-gitops`. Never commit a GitHub token, registry password or kubeconfig. Use separate read-only credentials for cluster pulls. Where direct Docker Hub pulls are blocked, confirm a supported mirror or ACR path and validate the deployed digest before rollout.
5. Confirm your Flux installation supports HelmRelease v2. Inspect existing Git sources and sync paths first. On an Arc-managed cluster, use the existing configuration management process for new resources and avoid competing controllers.

```bash
kubectl get gitrepositories.source.toolkit.fluxcd.io -A
kubectl get kustomizations.kustomize.toolkit.fluxcd.io -A
kubectl get crd helmreleases.helm.toolkit.fluxcd.io
```

## Connect local first

The [local](bootstrap/local.yaml) and [cloud](bootstrap/cloud.yaml) definitions are alternatives for separate clusters. Both use a dedicated Git source named `application-gitops`. Keep this source separate from any existing cluster bootstrap source. Never sync the repository root or both targets to one cluster.

For authenticated access, provision a read-only Git credential named `application-gitops-read` in the `flux-system` namespace through your normal secret-management process. The example uses HTTPS. The Jetson helper can omit the credential for a public source. The GitRepository must have access to the whole repository, including `artifacts/`. The Kustomization watches only the target's `apps` directory. The two Kustomizations start **suspended**. No workflow installs or resumes them.

For private container images, provision a separate image pull secret in `app-<app>` and set `pullSecret` in the corresponding settings file. Pre-create that namespace when needed. Use the same approach for application secrets referenced by `envSecret`. Restrict Helm installation privileges to the workload namespace where possible.

Review and merge the application's local release PR only after the chart, digest, architecture and settings match the intended target. Check that a valid HelmRelease exists before enabling local reconciliation. Change `spec.suspend` to `false` in the local Kustomization via the cluster's approved bootstrap process. Pruning is enabled, so removing a managed HelmRelease can uninstall its workload.

Verify the rollout and perform a functional test. Record the immutable image digest before proposing cloud promotion through a separate reviewed change. The preview in this starter performs no live promotion. Keep the cloud Kustomization suspended until the separate cloud cluster, credentials and release have been verified. Revert the complete release change, including chart and record, to roll back.
