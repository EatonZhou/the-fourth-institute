"""A tiny deterministic continuous cellular automaton; Python standard library only.

Run: python lenia_demo.py --steps 8 --size 24
The toroidal neighbourhood, normalized ring kernel and Gaussian growth are
computed afresh. No archived frames, downloaded models or instance APIs.
"""
import argparse
import json
import math


def simulate(size=24, steps=8):
    if not 8 <= size <= 64 or not 0 <= steps <= 100:
        raise ValueError('size must be 8..64 and steps 0..100')
    radius = 3
    kernel = [(dx, dy, math.exp(-((math.hypot(dx, dy) / radius - .5) / .15) ** 2 / 2))
              for dy in range(-radius, radius + 1) for dx in range(-radius, radius + 1)
              if 0 < math.hypot(dx, dy) <= radius]
    scale = sum(weight for _, _, weight in kernel)
    cells = [[.6 * math.exp(-((x-size/2)**2 + (y-size/2)**2) / 12)
              for x in range(size)] for y in range(size)]
    for _ in range(steps):
        updated = []
        for y in range(size):
            row = []
            for x in range(size):
                potential = sum(cells[(y+dy) % size][(x+dx) % size] * w for dx,dy,w in kernel) / scale
                growth = 2 * math.exp(-((potential - .15) / .035) ** 2 / 2) - 1
                row.append(min(1., max(0., cells[y][x] + .1 * growth)))
            updated.append(row)
        cells = updated
    return cells


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--steps', type=int, default=8)
    parser.add_argument('--size', type=int, default=24)
    args = parser.parse_args()
    cells = simulate(args.size, args.steps)
    print(json.dumps({'size': args.size, 'steps': args.steps,
                      'mass': sum(map(sum, cells)), 'cells': cells}))
