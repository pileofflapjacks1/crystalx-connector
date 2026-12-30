# CrystalX connector for Claude (prototype)

Lets Claude find new diffraction datasets, run CrystalX on them, and list what a crystallographer should check. It wraps [CrystalX](https://github.com/InternScience/CrystalX) without changing it. This is an independent project, not affiliated with the CrystalX authors, and it contains none of their code or model weights.

**Status:** prototype, not validated for scientific use. Automated tests use stand-ins for SHELXT, SHELXL and PLATON, because those programs are licensed separately. Run it on structures you have already solved before relying on it.

## How it works

```mermaid
flowchart TD
    you["<b>You</b><br/>put .hkl (measured data) and .ins<br/>(cell and formula) in the inbox folder"]
    ask["<b>Claude</b><br/>asks for a run"]
    subgraph lab["Lab computer: the measured data stays here"]
        job["<b>Connector</b><br/>copies the files to a new job folder,<br/>runs one job at a time"]
        s1["<b>1. SHELXT</b><br/>finds the space group<br/>and atom positions"]
        s2["<b>2. CrystalX, network 1</b><br/>picks an element for each atom<br/>from the formula you gave"]
        s3["<b>3. SHELXL</b><br/>fits the model to the data<br/>and lists the bonds"]
        s4["<b>4. CrystalX, network 2</b><br/>predicts how many hydrogens<br/>each atom carries"]
        s5["<b>5. SHELXL</b><br/>fits again with hydrogens,<br/>then with better weights"]
        s6["<b>6. PLATON</b><br/>runs the CheckCIF tests"]
        rev["<b>Connector review</b><br/>lists what a person should check"]
    end
    tell["<b>Claude</b><br/>explains the review"]
    decide["<b>You</b><br/>decide whether the structure is right"]
    you --> ask
    ask -->|start_analysis| job
    job --> s1
    s1 -->|positions| s2
    s2 -->|elements| s3
    s3 -->|refined atoms and bonds| s4
    s4 -->|hydrogen instructions| s5
    s5 -->|final structure, CIF| s6
    s6 -->|alerts| rev
    rev -->|get_review| tell
    tell --> decide
    decide -.->|wrong formula: correct it and run again| you
```

CrystalX's known problems enter at steps 2 and 4:

- **Step 2** can delete real atoms ([issue 1](https://github.com/InternScience/CrystalX/issues/1)), leave out an element with a small share of the formula ([issue 4](https://github.com/InternScience/CrystalX/issues/4)), and write the wrong cell contents, which gives the CIF a wrong formula and density ([issue 2](https://github.com/InternScience/CrystalX/issues/2)).
- **Step 4** has no rule for placing hydrogens on water and some OH groups ([issue 3](https://github.com/InternScience/CrystalX/issues/3)).

The review warns about each of these, but cannot fix them.

Raw `.hkl` data stays on the lab machine. Claude receives dataset names, job status, log extracts from failed runs, review results, and any output file it asks for. Reflection data embedded in a `.cif` is left out.

| Tool | Purpose |
| --- | --- |
| `check_setup` | Is anything missing on the server? |
| `list_datasets` | `.ins`/`.hkl` pairs in the inbox and their latest job |
| `start_analysis` | Run the full pipeline in the background |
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
- CrystalX deletes the weakest atoms when their number does not divide the cell contents, which happens with atoms on symmetry elements and with fractional formulas. The review warns about it but cannot restore them.
- Old jobs are never cleaned up.
- Check the licence terms for SHELX, PLATON and CrystalX before offering this as a shared service. The CrystalX repository has no licence file.

## Tests

From a clone of this repository, with CrystalX installed as above:

```bash
pip install -e ".[test]" && pytest
```

## License

[MIT](LICENSE), for this connector only. CrystalX, its model weights, SHELX and PLATON have their own terms.
