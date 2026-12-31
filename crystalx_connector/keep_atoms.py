"""Run CrystalX's element prediction without its step that deletes atoms.

CrystalX drops the last SHELXT atoms when their number does not divide the cell contents.
This starts the same program with that one step replaced, and logs how many atoms it kept.
CrystalX's own files are not changed. It runs as a plain script in CrystalX's Python, which
may not have the connector installed, so it must not import the connector.
"""

import contextlib
import io
import sys

if __name__ == "__main__":
    sys.path.pop(0)  # this folder, whose module names are not meant for CrystalX
    from crystalx_infer.pipelines import predict_heavy

    delete = predict_heavy.trim_shelxt_pred_for_unit_divisibility  # an error here means CrystalX has changed

    def keep(coordinates, elements, isotropy, total):
        with contextlib.redirect_stdout(io.StringIO()):  # its message would say that atoms were deleted
            kept = delete(coordinates, elements, isotropy, total)[-1]
        print(f"[crystalx-connector] kept_atoms={kept}", flush=True)
        return coordinates, elements, isotropy, 0

    predict_heavy.trim_shelxt_pred_for_unit_divisibility = keep
    predict_heavy.main()
