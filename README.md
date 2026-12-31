# CrystalX connector for Claude (prototype)

Lets Claude find new diffraction datasets, run CrystalX on them, and list what a crystallographer should check. It wraps [CrystalX](https://github.com/InternScience/CrystalX) without changing it. This is an independent project, not affiliated with the CrystalX authors, and it contains none of their code or model weights.

**Status:** prototype, not validated for scientific use. Automated tests use stand-ins for SHELXT, SHELXL and PLATON, because those programs are licensed separately. Run it on structures you have already solved before relying on it.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/pipeline-dark.svg">
  <img src="docs/pipeline-light.svg" width="800" alt="The pipeline. You put .hkl and .ins files in the inbox folder and Claude asks for a run. On the lab computer the connector copies the files, then six steps run: 1 SHELXT finds the atoms, 2 CrystalX network 1 names each atom, 3 SHELXL fits the model to the data, 4 CrystalX network 2 counts the hydrogens, 5 SHELXL fits again with hydrogens, 6 PLATON checks the result. The connector lists what to check, Claude explains it, and you decide.">
</picture>

The pictures show the actual output of each step for thpp (C10H10F2N4), an example from the cctbx project. R1 measures how far the model is from the data, so lower is better.

CrystalX's known problems enter at steps 2 and 4:

- **Step 2** can delete real atoms ([issue 1](https://github.com/InternScience/CrystalX/issues/1)), leave out an element with a small share of the formula ([issue 4](https://github.com/InternScience/CrystalX/issues/4)), and write the wrong cell contents, which gives the CIF a wrong formula and density ([issue 2](https://github.com/InternScience/CrystalX/issues/2)).
- **Step 4** has no rule for placing hydrogens on water and some OH groups ([issue 3](https://github.com/InternScience/CrystalX/issues/3)).

The review warns about each of these. A second run can avoid the deletion; the rest has to be corrected by hand.

Raw `.hkl` data stays on the lab machine. Claude receives dataset names, job status, log extracts from failed runs, review results, and any output file it asks for. Reflection data embedded in a `.cif` is left out.

| Tool | Purpose |
| --- | --- |
| `check_setup` | Is anything missing on the server? |
| `list_datasets` | `.ins`/`.hkl` pairs in the inbox and their latest job |
| `start_analysis` | Run the full pipeline in the background, optionally keeping atoms CrystalX would delete |
| `predict_elements` | Elements only, from pasted `.res` text (no SHELX needed) |
| `list_jobs`, `get_job` | Progress and errors |
| `get_review` | Formula, R factors, uncertain atoms, CheckCIF alerts |
| `get_result_file` | Final `.ins`, `.cif`, `.xyz` or CheckCIF text |

No tool can delete or overwrite data. Rerunning makes a new job.

## Install

Get CrystalX and create its conda environment:

```bash
git clone https://github.com/InternScience/CrystalX ~/crystalx/CrystalX
```

```bash
conda env create -f ~/crystalx/CrystalX/environment.yml
```

```bash
conda activate crystalx
```

On a Mac, `environment.yml` does not work because it needs CUDA. Create the environment from conda-forge instead. `cryptography` is listed because PyPI no longer has builds of it for Intel Macs:

```bash
conda create -n crystalx --override-channels -c conda-forge python=3.12 pytorch pytorch_geometric pytorch_scatter pytorch_cluster pytorch_sparse numpy scipy tqdm ase rdkit cctbx-base scikit-learn pip huggingface_hub cryptography
```

Install the connector in that environment:

```bash
pip install git+https://github.com/pileofflapjacks1/crystalx-connector
```

Download the model weights:

```bash
cd ~/crystalx/CrystalX/inference_repo && python -m crystalx_infer.tools.download_weights --repo-id Kaipengm2/CrystalX
```

Put `shelxt`, `shelxl` and `platon` on your `PATH`, or in CrystalX's `inference_repo/scripts/`. Linux and macOS only.

| Variable | Default |
| --- | --- |
| `CRYSTALX_INBOX` | `~/crystalx/inbox` |
| `CRYSTALX_JOBS` | `~/crystalx/jobs` |
| `CRYSTALX_INFERENCE_REPO` | `~/crystalx/CrystalX/inference_repo` |
| `CRYSTALX_TIMEOUT_S` | `3600` |
| `CRYSTALX_SETTLE_S` | `60` (how long files must be unchanged before a run) |

Each dataset is a pair such as `inbox/sample12/s12.ins` and `inbox/sample12/s12.hkl`.

## Use it from Claude Code

This runs locally, so nothing is exposed to the internet:

```bash
claude mcp add crystalx -- "$(which crystalx-connector)"
```

## Use it from the Claude app

Claude has to reach the server from the internet, so put an HTTPS proxy or tunnel in front of it. The server itself listens only on this machine.

```bash
export CRYSTALX_CONNECTOR_TOKEN="$(openssl rand -hex 32)"
```

```bash
crystalx-connector --http --public-host crystalx.example.org
```

Then add a custom connector in Claude:

- URL: `https://crystalx.example.org/mcp`
- Sign-in: API key, in the `Authorization` header, with the value `Bearer <your token>`

Everyone who uses that connector shares the token, and can see every dataset and job. Check your lab's data policy first.

Add `skills/crystalx-review` to Claude as a skill as well.

## Use it from Grok Bot

Grok Bot supports both [HTTP and stdio MCP connectors](https://docs.grok.com/grok-bot/mcp). After installing the connector, choose one transport.

**HTTP:** Set a bearer token of at least 32 characters in the shell that runs the server:

```bash
export CRYSTALX_CONNECTOR_TOKEN="$(openssl rand -hex 32)"
```

Run the HTTP server locally:

```bash
crystalx-connector --http
```

The server listens only on `127.0.0.1`, on port 8765 by default. If Grok Bot cannot reach it there, put an HTTPS proxy or tunnel on the same machine in front of it and start the server with `--public-host crystalx.example.org`. Add a custom MCP connector in Grok Bot for Streamable HTTP:

- URL: `http://127.0.0.1:8765/mcp` on the same machine, or `https://crystalx.example.org/mcp` through the proxy
- Header: `Authorization`, with the value `Bearer <your token>`, using the same token as the server

Keep the token out of the URL and shared files. Everyone who uses that token can see every dataset and job.

By default, HTTP requests with an `Origin` header are accepted only from `https://claude.ai`. If Grok Bot sends a different Origin, set the allowed origins to that client's origin (scheme, host and, if present, port) before starting the server. The Grok Bot Origin has not been verified. Requests without an `Origin` header still need the bearer token.

```bash
export CRYSTALX_ALLOWED_ORIGINS="https://claude.ai,https://client.example.org"
```

Replace `https://client.example.org` with the client's actual origin. The comma-separated list replaces the default list, so include `https://claude.ai` if you still use Claude. You can also pass `--allowed-origins`, which takes precedence over the environment variable. Restart the server after changing either setting.

**stdio:** If CrystalX and the connector are installed on the Bot's computer, add a custom MCP connector in Grok Bot with the full path to `crystalx-connector` as the command and no arguments. It uses stdio by default and does not need the HTTP bearer token. Set any `CRYSTALX_*` environment variables for that command. Grok Bot makes stdio connectors available to every Bot on your account.

Ask Grok Bot to run `check_setup` to check the connection. You can also provide `skills/crystalx-review` as a skill.

## Claude Duet

Duet uses the connectors and skills on your Claude account, but its public pages do not say whether that includes custom connectors. Test it by asking Duet to run "Check CrystalX setup". Then try a standing request, such as "each morning, list new CrystalX datasets, run them and tell me what needs checking".

## Trial with the published weights

Elements-only predictions were run on three solved structures from cctbx's test data (thpp, sucrose, cu3182). Element labels were removed, positions were jittered by about 0.04 Å, and the correct composition was supplied. These are idealised inputs made from finished structures, not real SHELXT output.

| Peak order given to the model | Wrong elements | Wrong elements that were flagged |
| --- | --- | --- |
| Heaviest first, as in good data | 6 of 345 (1.7%) | 2 of 6 |
| C, N, O and F in random order (harsh) | 54 of 690 (7.8%) | 4 of 54 |

**Low scores do not catch most errors.** Every review therefore says that unflagged atoms still need checking.

## Limits

- The review limits (90% probability, R1 0.10, wR2 0.25, 1 e/Å³) are uncalibrated starting points. Change them in `review.py`.
- One job runs at a time, also when several Claude Code sessions are open. Closing the session lets a running job finish, but its queued jobs are marked failed.
- Only the first SHELXT solution is used. Others are flagged.
- CrystalX can only assign elements listed in the input `SFAC` line. List every element that could be present. It can also leave out a listed element with a small share of the formula; the review warns when it does.
- CrystalX has no rule for placing H on water and some other O and N sites. The review names those atoms.
- CrystalX deletes the weakest atoms when their number does not divide the cell contents, which happens with atoms on symmetry elements and with fractional formulas. In trials nearly all of these atoms were real. The review warns about it and names the ones that left a residual peak behind. `start_analysis` with `keep_all_atoms` makes a second run without that step, and the review compares the two. The second run is not standard CrystalX, and it also keeps atoms that SHELXT placed wrongly. To find those peaks, the connector repeats CrystalX's last refinement with 100 peaks listed instead of 20.
- Old jobs are never cleaned up.
- Check the licence terms for SHELX, PLATON and CrystalX before offering this as a shared service. The CrystalX repository has no licence file.

## Tests

From a clone of this repository, with CrystalX installed as above:

```bash
pip install -e ".[test]" && pytest
```

Without CrystalX or PyTorch, the tests that need them are skipped and the rest still run. Use `pytest -rs` to see the skip reasons.

## License

[MIT](LICENSE), for this connector only. CrystalX, its model weights, SHELX and PLATON have their own terms.
