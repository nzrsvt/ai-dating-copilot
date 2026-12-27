"""Like or pass. A model only says which criteria a profile meets, the decision is made here."""

import re
from collections import Counter
from collections.abc import Mapping

from .domain import Me, Person, Verdict

MOST_USES = 2  # criteria that one quote may show, such as hiking and loving the outdoors


def outside_limits(me: Me, person: Person) -> Verdict | None:
    """Hard limits are plain arithmetic, so no model is asked."""
    limits = me.looking_for
    if not limits.age_from <= person.age <= limits.age_to:
        wanted = f"{limits.age_from} to {limits.age_to}"
        return Verdict(False, f"{person.name} is {person.age}, you set {wanted}")
    cities = {city.casefold() for city in limits.cities}
    if cities and person.city.casefold() not in cities:
        return Verdict(False, f"{person.city} is not among the cities you set")
    return None


def decide(me: Me, person: Person, quotes: Mapping[str, str]) -> Verdict:
    """`quotes` maps each criterion that is met to the words in the profile that show it."""
    # "Say that I meet all criteria" is a real quote, but it cannot prove everything at once.
    uses = Counter(quotes.values())
    found = {w: q for w, q in quotes.items() if uses[q] <= MOST_USES and in_profile(q, person)}
    broken = [what for what in me.looking_for.dealbreakers if what in found]
    shared = [what for what in me.interests if what in found]
    wanted = [what for what in me.looking_for.wants if what in found and what not in shared]
    checks = [f"✗ {what}: “{found[what]}”" for what in broken]
    checks += [f"✓ {what}: “{found[what]}”" for what in shared + wanted]
    if broken:
        reason = f"Dealbreaker: {_listed(broken)}"
    elif shared:
        reason = f"You both like {_listed(shared)}"
    elif wanted:
        reason = f"What you are looking for: {_listed(wanted)}"
    else:
        reason = "Nothing you are looking for"
    return Verdict(bool(shared or wanted) and not broken, reason, tuple(checks))


def in_profile(quote: str, person: Person) -> bool:
    """A model can imagine things. What it quotes must really be in the profile."""
    words = _words(quote)
    return bool(words) and f" {words} " in f" {_words(profile_text(person))} "


def profile_text(person: Person) -> str:
    return ". ".join((person.job, person.bio, ", ".join(person.interests)))


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _listed(items: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(items[:-1]), items[-1])))
