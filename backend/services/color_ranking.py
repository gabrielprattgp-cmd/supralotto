from collections import Counter
from itertools import combinations_with_replacement, permutations
from math import comb, exp, log, prod, sqrt


def rank_color_combinations(history, color_ids):
    """Rank unordered triples and replay each strategy before observing its target."""
    candidates = list(combinations_with_replacement(sorted(color_ids), 3))
    orders = {c: tuple(sorted(set(permutations(c)))) for c in candidates}
    fair = {c: len(orders[c]) / len(color_ids) ** 3 for c in candidates}
    fair_ties = [combo for combo in candidates if fair[combo] == max(fair.values())]
    frequencies, recent = Counter(), Counter()
    transitions = {}
    previous = None
    position_counts = [Counter() for _ in range(3)]
    methods = ("fair", "frequency", "recent", "transition", "adaptive", "position", "ensemble")
    experts = ("fair", "frequency", "recent", "transition", "position")
    expert_loss = dict.fromkeys(experts, 0.0)
    calibration = dict.fromkeys(methods, 0.0)
    windows = (5, 10, 20, 50, 100, 500, 1000)
    rolling = {window: [0, 0, 0, 0] for window in windows}
    paired = {m: [0, 0] for m in methods if m != "fair"}
    holdout = {m: [0, 0] for m in methods}
    validation = {method: [0, 0] for method in paired}
    adjacent_repeats = 0
    holdout_start = max(30, len(history) * 3 // 4)
    test_rounds = max(0, len(history) - holdout_start)
    validation_start = max(30, len(history) * 3 // 5)
    tuning_rounds = validation_start - 30
    validation_rounds = holdout_start - validation_start
    live = {"set1_rounds": 0, "set1_hits": 0, "top3_rounds": 0, "top3_hits": 0}

    def forecasts(index):
        following = transitions.get(previous, {})
        follow_total = sum(following.values())
        baseline = {c: (frequencies[c] + 24 * fair[c]) / (index + 24) for c in candidates}
        recent_total = sum(recent.values())
        recent_probability = {c: (recent[c] + 16 * fair[c]) / (recent_total + 16)
                              for c in candidates}
        transition_probability = {c: (following.get(c, 0) + 24 * baseline[c]) /
                                  (follow_total + 24) for c in candidates}
        # Blend three learned signals with the fair-dice prior.
        adaptive = {c: (0.50 * fair[c] + 0.20 * baseline[c] +
                        0.20 * recent_probability[c] + 0.10 * transition_probability[c])
                    for c in candidates}
        position_probs = [{color: (counts[color] + 4) / (index + 4 * len(color_ids))
                           for color in color_ids} for counts in position_counts]
        position = {combo: sum(prod(position_probs[i][color] for i, color in enumerate(order))
                               for order in orders[combo])
                    for combo in candidates}
        distributions = {
            "fair": fair, "frequency": baseline, "recent": recent_probability,
            "transition": transition_probability, "adaptive": adaptive, "position": position,
        }
        lowest_loss = min(expert_loss.values())
        weights = {method: exp(-0.10 * (loss - lowest_loss)) for method, loss in expert_loss.items()}
        total_weight = sum(weights.values())
        distributions["ensemble"] = {
            combo: sum(weights[method] * distributions[method][combo] for method in experts) / total_weight
            for combo in candidates
        }
        predictions = {method: sorted(candidates, key=probs.get, reverse=True)[:3]
                       for method, probs in distributions.items() if method != "fair"}
        predictions["fair"] = [fair_ties[(3 * index + slot) % len(fair_ties)] for slot in range(3)]
        return predictions, distributions

    def interval(hits, count):
        if not count:
            return None
        rate, z = hits / count, 1.96
        denominator = 1 + z * z / count
        center = (rate + z * z / (2 * count)) / denominator
        radius = z * sqrt(rate * (1 - rate) / count + z * z / (4 * count ** 2)) / denominator
        return [round(max(0.0, center - radius), 5), round(min(1.0, center + radius), 5)]

    fair_expected = {m: [0.0, 0.0] for m in methods}
    for index, row in enumerate(history):
        actual = tuple(sorted(row["dice"]))
        predictions, distributions = forecasts(index)
        if index >= 30:
            if index < holdout_start:
                fair_hit = actual in predictions["fair"]
                comparison = paired if index < validation_start else validation
                for method, counts in comparison.items():
                    hit = actual in predictions[method]
                    counts[0] += hit and not fair_hit
                    counts[1] += fair_hit and not hit
            else:
                for method, sets in predictions.items():
                    exact = actual == sets[0]
                    holdout[method][0] += exact
                    calibration[method] += (distributions[method][sets[0]] - exact) ** 2
                    holdout[method][1] += actual in sets
                    fair_expected[method][0] += fair[sets[0]]
                    fair_expected[method][1] += sum(fair[c] for c in sets)
        if all(row["picks"]):
            primary = tuple(sorted(row["picks"]))
            live["set1_rounds"] += 1
            live["set1_hits"] += actual == primary
            overlap = sum((Counter(primary) & Counter(actual)).values())
            for window, counts in rolling.items():
                if index >= len(history) - window:
                    counts[0] += 1
                    counts[1] += overlap == 3
                    counts[2] += 0 < overlap < 3
                    counts[3] += overlap == 0
            fields = row["strategy"].split(":")
            if len(fields) == 6 and fields[0] in {"exact-v1", "exact-v2"}:
                sets = [tuple(sorted(value)) for value in fields[3:]]
                if sets[0] == primary and len(set(sets)) == 3 and all(c in fair for c in sets):
                    live["top3_rounds"] += 1
                    live["top3_hits"] += actual in sets

        # Score before updating any model with this outcome.
        for method in experts:
            expert_loss[method] -= log(distributions[method][actual])
        for counts, color in zip(position_counts, row["dice"]):
            counts[color] += 1
        if previous is not None:
            adjacent_repeats += actual == previous
            transitions.setdefault(previous, Counter())[actual] += 1
        frequencies[actual] += 1
        for c in recent:
            recent[c] *= 0.985
        recent[actual] += 1
        previous = actual

    # Select using earlier tuning rounds only. Report the later holdout
    # separately so its results cannot influence the active strategy.
    def qualifies(counts, rounds, threshold):
        wins, losses = counts
        if rounds < 100 or wins - losses < 5:
            return False
        disagreements = wins + losses
        tail = sum(comb(disagreements, k) for k in range(losses + 1))
        return tail / (1 << disagreements) <= threshold

    eligible = [m for m, counts in paired.items() if qualifies(counts, tuning_rounds, 0.05 / len(paired))]
    candidate = max(eligible, key=lambda m: paired[m][0] - paired[m][1], default="fair")
    promoted = candidate != "fair" and qualifies(validation[candidate], validation_rounds, 0.05)
    selected = candidate if promoted else "fair"
    rankings, distributions = forecasts(len(history))
    sets = rankings[selected]
    primary = sets[0]
    agreement_count = sum(ranked[0] == primary for ranked in rankings.values())
    total_rounds = len(history)
    entropy = -sum((count / total_rounds) * log(count / total_rounds, 2)
                   for count in frequencies.values())
    return sets, {
        "strategy": selected,
        "tuning_rounds": tuning_rounds,
        "validation_rounds": validation_rounds,
        "diagnostics": {
            "combination_entropy_bits": round(entropy, 3),
            "adjacent_repeats": adjacent_repeats,
            "adjacent_pairs": max(0, total_rounds - 1),
        },
        "candidate_count": len(candidates),
        "holdout_rounds": test_rounds,
        "model_version": "exact-v2",
        "next_saved_round": len(history) + 1,
        "primary_probability": round(distributions[selected][primary], 6),
        "primary_fair_probability": round(fair[primary], 6),
        "agreement": {"agree": agreement_count, "models": len(rankings)},
        "data_sufficiency": "sufficient for comparison" if min(tuning_rounds, validation_rounds, test_rounds) >= 100 else "limited history",
        "rolling": {window: dict(zip(("rounds", "exact", "partial", "miss"), counts))
                    for window, counts in rolling.items()},
        "holdout": {m: {"set1": hits[0], "top3": hits[1],
                        "fair_expected_top3": round(fair_expected[m][1], 2),
                        "set1_interval95": interval(hits[0], test_rounds),
                        "top3_interval95": interval(hits[1], test_rounds),
                        "primary_brier": round(calibration[m] / test_rounds, 6) if test_rounds else None}
                    for m, hits in holdout.items()},
        "live": live,
        "tracking": ":".join(("exact-v2", selected, str(len(history)), *map("".join, sets))),
    }
