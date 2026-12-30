"""Versioned automotive query normalization and synonym expansion (DX-SRCH-001 §4.1).

Synonym dictionaries only broaden keyword retrieval; they never infer or fabricate
canonical vehicle fitment compatibility (`PartCompatibility` remains authoritative).
"""

import re
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Tuple

SYNONYM_DICTIONARY_VERSION = 'DX-SRCH-SYN-1'

# Bidirectional synonym clusters keyed by normalized lowercase token/phrase.
_SYNONYM_GROUPS: Tuple[FrozenSet[str], ...] = (
    frozenset({'tire', 'tyre'}),
    frozenset({'tires', 'tyres'}),
    frozenset({'bumper', 'fender'}),
    frozenset({'bonnet', 'hood'}),
    frozenset({'windshield', 'windscreen'}),
    frozenset({'boot', 'trunk'}),
    frozenset({'silencer', 'muffler'}),
    frozenset({'indicator', 'blinker', 'turn signal'}),
    frozenset({'wing mirror', 'side mirror'}),
    frozenset({'brake disc', 'brake rotor'}),
    frozenset({'disc', 'rotor'}),
    frozenset({'discs', 'rotors'}),
    frozenset({'alternator', 'generator'}),
    frozenset({'petrol', 'gasoline'}),
    frozenset({'alloy wheel', 'rim'}),
    frozenset({'accumulator', 'car battery', 'battery'}),
)


def _build_synonym_index() -> Dict[str, Tuple[str, ...]]:
    index: Dict[str, set] = {}
    for group in _SYNONYM_GROUPS:
        for term in group:
            peers = index.setdefault(term, set())
            peers.update(group)
    return {k: tuple(sorted(v)) for k, v in index.items()}


SYNONYM_INDEX: Dict[str, Tuple[str, ...]] = _build_synonym_index()

_VIN_RE = re.compile(r'^[A-HJ-NPR-Z0-9]{11,17}$')
_STOPWORDS = frozenset({'for', 'and', 'the', 'near', 'with', 'in', 'on', 'to', 'a', 'an', 'of'})
MAX_QUERY_TOKENS = 12
MAX_EXPANDED_TERMS = 24


@dataclass(frozen=True)
class NormalizedSearchIntent:
    raw_query: str
    normalized_query: str
    tokens: Tuple[str, ...]
    expanded_terms: Tuple[str, ...]
    synonym_matches_used: Tuple[str, ...] = field(default_factory=tuple)
    vin_candidate: Optional[str] = None
    mpn_candidate: Optional[str] = None
    is_unique_vehicle_lookup: bool = False
    synonym_version: str = SYNONYM_DICTIONARY_VERSION


def normalize_vin_or_code(value: str) -> str:
    return re.sub(r'[^A-Z0-9]', '', (value or '').strip().upper())


def normalize_search_query(raw_query: str, category: str = 'ALL') -> NormalizedSearchIntent:
    cleaned = re.sub(r'\s+', ' ', (raw_query or '').strip())
    lowered = cleaned.lower()
    raw_tokens = [tok for tok in re.findall(r'[a-z0-9\-/\.]+', lowered) if tok and tok not in _STOPWORDS][:MAX_QUERY_TOKENS]

    expanded: List[str] = []
    synonyms_used: List[str] = []

    def _add_term(term: str, *, is_synonym: bool = False):
        if len(expanded) >= MAX_EXPANDED_TERMS:
            return
        if term and term not in expanded:
            expanded.append(term)
            if is_synonym and term not in synonyms_used:
                synonyms_used.append(term)

    _add_term(lowered)

    # Check multi-word phrases first, then individual tokens
    for phrase, peers in SYNONYM_INDEX.items():
        if ' ' in phrase and phrase in lowered:
            for peer in peers:
                _add_term(peer, is_synonym=(peer != phrase))

    for tok in raw_tokens:
        _add_term(tok)
        if tok in SYNONYM_INDEX:
            for peer in SYNONYM_INDEX[tok]:
                _add_term(peer, is_synonym=(peer != tok))
        else:
            # Handle simple plural normalization e.g. rotors -> rotor / discs -> disc
            singular = tok[:-1] if len(tok) > 3 and tok.endswith('s') else tok
            if singular in SYNONYM_INDEX:
                for peer in SYNONYM_INDEX[singular]:
                    _add_term(peer, is_synonym=(peer != tok))

    alnum_code = normalize_vin_or_code(cleaned)
    vin_candidate = alnum_code if _VIN_RE.match(alnum_code) and any(c.isdigit() for c in alnum_code) and any(c.isalpha() for c in alnum_code) else None

    mpn_candidate = None
    if len(raw_tokens) == 1 and any(c.isdigit() for c in raw_tokens[0]) and len(raw_tokens[0]) >= 4:
        mpn_candidate = cleaned.upper()

    is_unique_vehicle_lookup = bool(vin_candidate) or (
        category == 'VEHICLES' and len(alnum_code) >= 5 and len(alnum_code) <= 12 and any(c.isdigit() for c in alnum_code) and len(raw_tokens) <= 2
    )

    return NormalizedSearchIntent(
        raw_query=cleaned,
        normalized_query=lowered,
        tokens=tuple(raw_tokens),
        expanded_terms=tuple(expanded),
        synonym_matches_used=tuple(synonyms_used),
        vin_candidate=vin_candidate,
        mpn_candidate=mpn_candidate,
        is_unique_vehicle_lookup=is_unique_vehicle_lookup,
    )
