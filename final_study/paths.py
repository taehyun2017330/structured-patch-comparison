"""Where the analysis finds its inputs. Order: environment variable, then a folder inside this repository (where
scripts/fetch_records.sh unpacks the released records), then the original cluster path."""
import os, pathlib

HERE = pathlib.Path(__file__).resolve().parent
_CLUSTER = pathlib.Path("/fs/nexus-projects/Generative_Detection/workspace/courses/final-study")


def _pick(env, local, cluster):
    if os.environ.get(env):
        return pathlib.Path(os.environ[env])
    return local if local.exists() else cluster


RUNS = _pick("SEL_RUNS", HERE / "records" / "runs", _CLUSTER / "runs")
EXPERIMENTS = _pick("SEL_EXPERIMENTS", HERE / "records" / "experiments" / "evaluation" / "verified",
                    _CLUSTER / "data" / "experiments" / "evaluation" / "verified")
PATCHES = _pick("SEL_PATCHES", HERE / "records" / "patches", _CLUSTER / "data" / "patches")
