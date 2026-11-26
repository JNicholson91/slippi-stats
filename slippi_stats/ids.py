"""Lookup tables for Melee / Slippi external IDs.

Sources: project-slippi replay spec + the community ID tables. Verified against
real replays in this archive (see tests/).
"""

# External character IDs, as they appear in the Game Start block (0x36).
CHARACTERS = {
    0: "Captain Falcon",
    1: "Donkey Kong",
    2: "Fox",
    3: "Mr. Game & Watch",
    4: "Kirby",
    5: "Bowser",
    6: "Link",
    7: "Luigi",
    8: "Mario",
    9: "Marth",
    10: "Mewtwo",
    11: "Ness",
    12: "Peach",
    13: "Pikachu",
    14: "Ice Climbers",
    15: "Jigglypuff",
    16: "Samus",
    17: "Yoshi",
    18: "Zelda",
    19: "Sheik",
    20: "Falco",
    21: "Young Link",
    22: "Dr. Mario",
    23: "Roy",
    24: "Pichu",
    25: "Ganondorf",
    26: "Master Hand",
    27: "Wireframe Male",
    28: "Wireframe Female",
    29: "Giga Bowser",
    30: "Crazy Hand",
    31: "Sandbag",
    32: "Popo",
}

# Internal character IDs, as they appear in the UBJSON metadata `characters` map.
INTERNAL_CHARACTERS = {
    0: "Mario",
    1: "Fox",
    2: "Captain Falcon",
    3: "Donkey Kong",
    4: "Kirby",
    5: "Bowser",
    6: "Link",
    7: "Sheik",
    8: "Ness",
    9: "Peach",
    10: "Popo",
    11: "Nana",
    12: "Pikachu",
    13: "Samus",
    14: "Yoshi",
    15: "Jigglypuff",
    16: "Mewtwo",
    17: "Luigi",
    18: "Marth",
    19: "Zelda",
    20: "Young Link",
    21: "Dr. Mario",
    22: "Falco",
    23: "Pichu",
    24: "Mr. Game & Watch",
    25: "Ganondorf",
    26: "Roy",
}

STAGES = {
    2: "Fountain of Dreams",
    3: "Pokemon Stadium",
    4: "Princess Peach's Castle",
    5: "Kongo Jungle",
    6: "Brinstar",
    7: "Corneria",
    8: "Yoshi's Story",
    9: "Onett",
    10: "Mute City",
    11: "Rainbow Cruise",
    12: "Jungle Japes",
    13: "Great Bay",
    14: "Hyrule Temple",
    15: "Brinstar Depths",
    16: "Yoshi's Island",
    17: "Green Greens",
    18: "Fourside",
    19: "Mushroom Kingdom I",
    20: "Mushroom Kingdom II",
    22: "Venom",
    23: "Poke Floats",
    24: "Big Blue",
    25: "Icicle Mountain",
    26: "Icetop",
    27: "Flat Zone",
    28: "Dream Land N64",
    29: "Yoshi's Island N64",
    30: "Kongo Jungle N64",
    31: "Battlefield",
    32: "Final Destination",
}

# The six stages in the ranked / tournament starter pool.
LEGAL_STAGES = frozenset({2, 3, 8, 28, 31, 32})

PLAYER_TYPES = {0: "human", 1: "cpu", 2: "demo", 3: "empty"}

GAME_END_METHODS = {
    0: "unresolved",
    1: "TIME!",
    2: "GAME!",
    3: "resolved",
    7: "No Contest",
}


def character_name(external_id):
    if external_id is None:
        return None
    return CHARACTERS.get(external_id, "Unknown (%s)" % external_id)


def internal_character_name(internal_id):
    if internal_id is None:
        return None
    return INTERNAL_CHARACTERS.get(internal_id, "Unknown (%s)" % internal_id)


def stage_name(stage_id):
    if stage_id is None:
        return None
    return STAGES.get(stage_id, "Unknown (%s)" % stage_id)


def end_method_name(method):
    if method is None:
        return None
    return GAME_END_METHODS.get(method, "Unknown (%s)" % method)
