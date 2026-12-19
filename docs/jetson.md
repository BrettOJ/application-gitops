# Connect the Jetson cluster without starting a rollout

Use a reviewed checkout of this repository on a trusted machine with Python 3.9+, kubectl, a Jetson kubeconfig and an existing Flux installation in `flux-system`. The cluster needs outbound access to GitHub and Docker Hub. GitHub Actions never connects to Kubernetes.

## Check the cluster first

From the repository root, list contexts and set `CTX` to the actual Jetson context. The helper always passes this context to kubectl. Check the API server and node names before continuing. No GPU runtime is needed for this HTTP sample.

```bash
kubectl config get-contexts
CTX='replace-with-jetson-context'
kubectl --context "$CTX" cluster-info
kubectl --context "$CTX" get nodes -L kubernetes.io/arch
kubectl --context "$CTX" get gitrepositories,kustomizations,helmreleases -A
python3 scripts/prepare-jetson.py --context "$CTX"
```

The default run reads cluster state only. It checks an available Linux ARM64 node without blocking taints, Flux source, Kustomize and Helm controllers, the served API versions, and local source and sync conflicts. Confirm that no other sync or HelmRelease consumes this new source across namespaces. Leave any existing cluster bootstrap, Istio and certificate configuration in place. If Flux is missing, prepare it separately before continuing.

## Connect when ready

Use a dedicated Docker Hub **read-only** token for the image repository. Keep publishing credentials on the GitHub side. The local release references `registry-read` in `app-sample-orders`. The helper accepts a pre-provisioned `kubernetes.io/dockerconfigjson` secret or prompts privately for the token when the secret is absent.

For this public GitHub repository, use anonymous read access. Replace the Docker Hub login with the user for the pull token. The `--public` switch applies only to GitHub. It omits the GitRepository secret reference in the cluster and never changes repository visibility.

```bash
python3 scripts/prepare-jetson.py --context "$CTX" --connect --public --docker-user '<docker-login>'
```

For a private Git repository, omit `--public` and supply `--github-user '<github-login>'`. The HTTPS Git credential must have Contents read-only for this repository. The helper uses an existing `application-gitops-read` secret in `flux-system` if present. Otherwise it prompts for that separate token. Never supply tokens in arguments or files. Before changing repository visibility, migrate an anonymous source to authenticated access through the cluster configuration process.

The connection step creates missing resources only. It waits for the `application-gitops` GitRepository to fetch main, checks the revision, and keeps `application-releases-local` suspended. It creates the application namespace and pull secret if needed. A failure can leave some resources created. Inspect them and rerun with the same options. The helper never overwrites credentials, resumes reconciliation or applies a HelmRelease. A successful connection verifies a Git fetch. An actual image pull remains to be verified during rollout.

```bash
kubectl --context "$CTX" -n flux-system get gitrepository application-gitops
kubectl --context "$CTX" -n flux-system get kustomization application-releases-local -o jsonpath='{.spec.suspend}{"\n"}'
```

Expect a Ready Git source and `true` for suspend. **Stop here during preparation.** Use the [manual pilot workflow](https://github.com/BrettOJ/application-modernization/blob/main/docs/jetson-pilot.md) when ready to publish. Keep cloud sync separate.

## First rollout after approval

Review the generated local release PR. Confirm `clusters/local/apps/sample-orders.yaml` targets `app-sample-orders`, the chart is in `artifacts/local/sample-orders/chart`, and the digest matches the verified multi-platform image. Check the entire watched directory before merging. The Kustomization prunes removed releases. Preview artifacts with `example.invalid` must stay out of the watched directory.

After the reviewed PR is merged and the source has fetched that commit, the cluster owner can set `spec.suspend` to `false` through the approved bootstrap process. For a standalone sync created by this helper, the equivalent explicit action is `flux --context "$CTX" resume kustomization application-releases-local -n flux-system`. Resuming applies all manifests under `clusters/local/apps`.

```bash
kubectl --context "$CTX" -n flux-system get helmrelease app-sample-orders
kubectl --context "$CTX" -n app-sample-orders rollout status deployment/sample-orders --timeout=15m
kubectl --context "$CTX" -n app-sample-orders get pods -o wide
kubectl --context "$CTX" -n app-sample-orders port-forward svc/sample-orders 18080:8080
```

In another terminal run `curl --fail http://127.0.0.1:18080/ready` and expect `{"ready":true}`. Check the running image digest against the release. Roll back by reverting the complete release change in Git. Reverting an initial install can uninstall the workload when pruning is enabled. Suspending sync alone leaves running workloads in place.
