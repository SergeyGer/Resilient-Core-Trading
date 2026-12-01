package com.resilientcore.sentinel;

import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;

/**
 * Deterministic online Half-Space Trees candidate.
 *
 * <p>An ensemble of random projection trees scores an observation before learning from it. Features
 * are normalised with the observed training range, splits are random hyperplanes in that range and
 * the score is the mean inverse leaf mass: a rare region has little learned mass and scores high.
 * Random decisions derive from a fixed seed and the node code, which keeps training, calibration and
 * holdout runs identical across JVMs.</p>
 */
final class HalfSpaceTrees {
    static final int TREES = 50;
    static final int MAX_DEPTH = 12;

    private final long seed;
    private final Map<Long, Long>[] masses;
    private final double[] minimum;
    private final double[] maximum;
    private long learned;

    @SuppressWarnings("unchecked")
    HalfSpaceTrees(long seed) {
        this.seed = seed;
        this.masses = new Map[TREES];
        for (int tree = 0; tree < TREES; tree++) {
            masses[tree] = new HashMap<>();
        }
        this.minimum = new double[Features.DIMENSIONS];
        this.maximum = new double[Features.DIMENSIONS];
        Arrays.fill(maximum, 1.0);
    }

    @SuppressWarnings("unchecked")
    private HalfSpaceTrees(long seed, Map<Long, Long>[] masses, double[] minimum, double[] maximum,
                           long learned) {
        this.seed = seed;
        this.masses = masses;
        this.minimum = minimum.clone();
        this.maximum = maximum.clone();
        this.learned = learned;
    }

    long learned() {
        return learned;
    }

    /** Score-before-learn: no state is changed by this method. */
    double score(double[] features) {
        double[] normalized = normalized(features);
        double total = 0.0;
        for (int tree = 0; tree < TREES; tree++) {
            long code = 0L;
            for (int depth = 0; depth < MAX_DEPTH; depth++) {
                code = (code << 1) | direction(tree, code, normalized);
            }
            long leafMass = masses[tree].getOrDefault(code, 0L);
            total += 1.0 / (leafMass + 1.0);
        }
        return total / TREES;
    }

    void learn(double[] features) {
        for (int dimension = 0; dimension < Features.DIMENSIONS; dimension++) {
            minimum[dimension] = Math.min(minimum[dimension], features[dimension]);
            maximum[dimension] = Math.max(maximum[dimension], features[dimension]);
        }
        double[] normalized = normalized(features);
        for (int tree = 0; tree < TREES; tree++) {
            long code = 0L;
            for (int depth = 0; depth < MAX_DEPTH; depth++) {
                code = (code << 1) | direction(tree, code, normalized);
            }
            masses[tree].merge(code, 1L, Long::sum);
        }
        learned++;
    }

    /** Deep copy so calibration can score without mutating the frozen model state. */
    @SuppressWarnings("unchecked")
    HalfSpaceTrees copy() {
        Map<Long, Long>[] cloned = new Map[TREES];
        for (int tree = 0; tree < TREES; tree++) {
            cloned[tree] = new HashMap<>(masses[tree]);
        }
        return new HalfSpaceTrees(seed, cloned, minimum, maximum, learned);
    }

    private double[] normalized(double[] features) {
        double[] normalized = new double[Features.DIMENSIONS];
        for (int dimension = 0; dimension < Features.DIMENSIONS; dimension++) {
            double range = maximum[dimension] - minimum[dimension];
            normalized[dimension] = range <= 1e-9 ? 0.0
                    : (features[dimension] - minimum[dimension]) / range;
        }
        return normalized;
    }

    private int direction(int tree, long code, double[] normalized) {
        long mixed = mix(seed ^ (tree * 0x9E3779B97F4A7C15L) ^ (code * 0xD1B54A32D192ED03L));
        int featureIndex = (int) Math.floorMod(mixed, Features.DIMENSIONS);
        double threshold = (mix(mixed) >>> 11) * 0x1.0p-53;
        return normalized[featureIndex] < threshold ? 0 : 1;
    }

    private static long mix(long value) {
        long z = value + 0x9E3779B97F4A7C15L;
        z = (z ^ (z >>> 30)) * 0xBF58476D1CE4E5B9L;
        z = (z ^ (z >>> 27)) * 0x94D049BB133111EBL;
        return z ^ (z >>> 31);
    }
}
