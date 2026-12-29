"""Elevation-only quality for simultaneous 2Ka+S contacts."""

OBJECTIVES = ("duration", "shortest", "quality")
# Three links, 90 degrees each. CP-SAT stores elevation in centidegrees.
QUALITY_SCALE = 27000


def elevation_quality(elevation_deg):
    return min(90., max(0., float(elevation_deg))) / 90.


def objective_metrics(days, segments):
    count = total = 0
    for segment in segments:
        for sample in segment["samples"]:
            for link in sample["links"]:
                total += round(link["elevation_deg"] * 100)
                count += 1
    mean = total / (100 * max(1, count))
    return dict(shortest_coverage_s=min((x["coverage_s"] for x in days), default=0),
                average_elevation_deg=round(mean, 6), average_quality=round(mean / 90, 8))
