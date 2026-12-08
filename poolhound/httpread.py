"""Reading a reply from a service we do not run, with a ceiling.

`r.read()` on a urllib response reads to the end, however far that is, and
urlopen's timeout bounds each socket read rather than the whole reply. On a
workstation an enormous or endless reply from Open-Meteo or Leslie's is just
memory; on the server the job reading it has a few hundred MB in a container with a
hard limit. Every reply from outside is read through here: up to `cap` bytes,
and a reply longer than that is refused rather than truncated -- half a JSON
document or half a page parsed as if whole is a quieter failure than an error.
"""

# A JSON API answer (Open-Meteo's history, Leslie's results) is tens of KB.
JSON_CAP = 4 * 1024 * 1024
# A whole HTML page from a vendor's site.
PAGE_CAP = 8 * 1024 * 1024
# An error body, kept only for the reason it gives.
ERROR_CAP = 64 * 1024


class TooLarge(ValueError):
    """The reply ran past its ceiling."""


def read_capped(resp, cap, what="the reply"):
    """At most `cap` bytes of `resp`; TooLarge when there is more."""
    data = resp.read(cap + 1)
    if len(data) > cap:
        raise TooLarge(f"{what} is larger than {cap >> 10} KB; refused rather than read whole")
    return data


def read_head(resp, n=ERROR_CAP):
    """The first `n` bytes of `resp`, for a caller that keeps only a prefix
    (a status line's worth of detail). Never refuses: the rest is not read."""
    return resp.read(n)
