def explain(decision, reasons, matched, facts):
    description = f"{decision} ({', '.join(reasons)})"
    if matched:
        description += f" by {', '.join(matched)}"
    if facts:
        description += ". Facts: " + ", ".join(
            f"{name}={value}" for name, value in facts.items()
        )
    return description
