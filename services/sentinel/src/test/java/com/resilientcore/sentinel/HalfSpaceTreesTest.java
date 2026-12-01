package com.resilientcore.sentinel;

import org.junit.jupiter.api.Test;

import java.util.Random;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class HalfSpaceTreesTest {
    private static double[] normalVector(Random random) {
        return new double[]{0.2 + random.nextDouble() * 0.1, 0.15 + random.nextDouble() * 0.1,
                0.2 + random.nextDouble() * 0.15, 0.5 + random.nextDouble() * 0.1,
                0.2 + random.nextDouble() * 0.1, 0.8 + random.nextDouble() * 0.1,
                0.05 + random.nextDouble() * 0.1, 0.0};
    }

    @Test
    void trainingIsDeterministicForTheSameSeed() {
        HalfSpaceTrees first = new HalfSpaceTrees(7L);
        HalfSpaceTrees second = new HalfSpaceTrees(7L);
        Random random = new Random(11L);
        for (int index = 0; index < 200; index++) {
            double[] vector = normalVector(random);
            first.learn(vector);
            second.learn(vector);
        }
        double[] probe = normalVector(new Random(99L));
        assertEquals(first.score(probe), second.score(probe), 1e-12);
    }

    @Test
    void rareRegionScoresHigherThanTheLearnedBaseline() {
        HalfSpaceTrees model = new HalfSpaceTrees(3L);
        Random random = new Random(5L);
        for (int index = 0; index < 400; index++) {
            model.learn(normalVector(random));
        }
        double baseline = model.score(normalVector(random));
        double anomaly = model.score(new double[]{0.95, 0.9, 0.95, 1.0, 0.95, 1.0, 1.0, 0.9});
        assertTrue(anomaly > baseline, "anomaly " + anomaly + " baseline " + baseline);
    }

    @Test
    void scoreDoesNotMutateTheModel() {
        HalfSpaceTrees model = new HalfSpaceTrees(9L);
        Random random = new Random(13L);
        for (int index = 0; index < 100; index++) {
            model.learn(normalVector(random));
        }
        long learned = model.learned();
        double first = model.score(new double[]{0.9, 0.9, 0.9, 1.0, 0.9, 1.0, 1.0, 1.0});
        double second = model.score(new double[]{0.9, 0.9, 0.9, 1.0, 0.9, 1.0, 1.0, 1.0});
        assertEquals(first, second, 1e-12);
        assertEquals(learned, model.learned());
    }

    @Test
    void copyKeepsTheFrozenState() {
        HalfSpaceTrees model = new HalfSpaceTrees(4L);
        Random random = new Random(17L);
        for (int index = 0; index < 120; index++) {
            model.learn(normalVector(random));
        }
        HalfSpaceTrees copy = model.copy();
        double[] probe = new double[]{0.4, 0.3, 0.2, 0.6, 0.3, 0.9, 0.1, 0.0};
        assertEquals(model.score(probe), copy.score(probe), 1e-12);
        assertEquals(model.learned(), copy.learned());
    }
}
