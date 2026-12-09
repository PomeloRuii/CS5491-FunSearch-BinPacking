"""Post-validity, pre-evaluation filters retaining fully evaluated representatives only."""

import math
import re


def exact_source(source, name):
    """Normalize transport markdown fences and function header name for exact matching.

    Args:
        source: Raw candidate source code string returned by the model or fixture.
        name: Expected function name in the candidate header (e.g. ``priority_v1``).

    Returns:
        Normalized Python source string with the single candidate header rewritten
        to ``def priority(``.

    Raises:
        ValueError: If markdown code fences are malformed or the header is missing
            or duplicated.
    """
    code = source.strip()
    if code.startswith('```'):
        match = re.fullmatch(r'```(?:python|py)?\s*\n([\s\S]*?)\n```', code)
        if not match:
            raise ValueError('Malformed source fence')
        code = match.group(1)
    # Only transport/version naming is normalized; internal whitespace, comments,
    # expressions, annotations and identifiers remain byte-for-byte significant.
    needle = 'def ' + name + '('
    if code.count(needle) != 1:
        raise ValueError('Unexpected function header')
    return code.replace(needle, 'def priority(', 1)


class Representatives:
    """In-memory index of fully evaluated representatives for exact and behavioral lookup."""

    def __init__(self):
        """Initialize empty source, behavioral-vector, and ordered representative stores."""
        self.sources = {}
        self.behaviors = {}
        self.all = []

    def retain(self, candidate_id, source, fingerprint, scores):
        """Register a completely evaluated candidate as an exact/behavioral representative.

        Args:
            candidate_id: Integer candidate identifier.
            source: Normalized source string returned by :func:`exact_source`.
            fingerprint: Optional sequence of selected bin indices, or ``None``.
            scores: Mapping from dataset family names to finite numeric scores.

        Returns:
            Stored representative dictionary containing aggregate mean score.

        Raises:
            ValueError: If ``scores`` is empty or contains non-finite values.
        """
        if not scores or any(type(x) not in (int, float) or not math.isfinite(x) for x in scores.values()):
            raise ValueError('Only complete finite evaluated representatives may be retained')
        rep = {
            'candidate_id': candidate_id,
            'source': source,
            'fingerprint': fingerprint,
            'scores': scores,
            'score': sum(scores.values()) / len(scores),
        }
        self.all.append(rep)
        self.sources.setdefault(source, rep)
        if fingerprint is not None:
            self.behaviors.setdefault(tuple(fingerprint), rep)
        return rep

    def exact(self, source):
        """Look up a previously evaluated representative by normalized source string."""
        return self.sources.get(source)

    def behavioral(self, decisions):
        """Look up a previously evaluated representative by its probe decision vector."""
        return self.behaviors.get(tuple(decisions))

    def wire(self):
        """Serialize behavioral representatives into the JSON-safe worker payload format."""
        return [
            {'candidate_id': r['candidate_id'], 'decisions': r['fingerprint']}
            for r in self.behaviors.values()
        ]
