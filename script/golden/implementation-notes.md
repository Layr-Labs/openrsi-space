# Implementation notes

- Golden tests the current Workspace checkout and records its full HEAD.
  The source pins cover the other repositories that Golden builds or reads.
- Installation invokes the real launcher with `--help` first. The manager only
  starts after both seed archives pass digest checks. The macOS sandbox allows
  loopback and the selected Docker Unix socket. Doctor tests a direct outbound
  TCP connection under that profile before the manager starts.
- The Docker adapter leaves the default bridge in use. It applies ownership
  labels, scopes the gateway image tag, and selects the fixture launcher and
  bind user on gateway creates. The last step is necessary because the product
  supplies its own entry point, overriding the image's appended CMD.
- The gateway Dockerfile keeps its original digest-pinned base and pinned
  requirements install. It gains only the fixture layers. The selected daemon
  may acquire public build inputs under the updated D3.
- Git archives supply all source trees. The fixture modifies the extracted
  gateway tree in scratch. Golden leaves the source clones read-only.
- The temporary manager environment uses the cached setuptools pin for the
  editable build. The command still uses the README installer and
  locked runtime packages.
- The digest-addressed Echo evaluator stays cached. It has no invocation
  label, and another run on the same daemon can reuse it. Cleanup removes
  images that have the invocation label.
- The gateway labels its fixture layers before it copies the generated key.
  Legacy Docker builders retain intermediate layers. The label covers those
  layers so cleanup can remove them along with the final image.
- The batch shares a private gateway tag. The adapter locks its first build
  and reuses the image for later workers to avoid the legacy builder tag race.
- The pinned tree check walks the selected snapshot's objects without walking
  its parents. The provided partial clones contain the pinned trees and lack
  some older blobs that Golden never reads.
- The bind write probe includes the pinned gateway's directory mode change.
  On dedicated Colima, the host UID could create a file but could not set the
  usage directory mode. A probe that only created a file let the gateway
  start with the host UID and fail its health check.
