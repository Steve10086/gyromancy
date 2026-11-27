package com.astune.gyromancy.symbol;

import java.io.BufferedInputStream;
import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.io.IOException;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;

/**
 * Pure-Java float32 forward inference engine for the four tiny learned skeleton
 * models (branch, edge_encoder, edge_cost, and 5-fold verifier ensemble).
 *
 * <p>Replaces the 84 MB ONNX Runtime native dependency with ~440 KB of raw
 * binary weights and zero JNI overhead.</p>
 */
final class LearnedSkeletonNet {
    private static final double SQRT_2_INV = 1.0 / Math.sqrt(2.0);
    private static final float LAYER_NORM_EPS = 1.0E-5F;
    private static final int VERIFIER_FOLDS = 5;

    // ── Branch detector ──
    private final float[] brConv0W, brConv0B;
    private final float[] brConv2W, brConv2B;
    private final float[] brLin0W, brLin0B, brLn1W, brLn1B, brLin3W, brLin3B;

    // ── Edge encoder ──
    private final float[] encPath0W, encPath0B;
    private final float[] encPath2W, encPath2B;
    private final float[] encPath4W, encPath4B;
    private final float[] encPath8W, encPath8B;
    private final float[] encCtx0W, encCtx0B, encCtx2W, encCtx2B;
    private final float[] encLn0W, encLn0B, encLin1W, encLin1B;

    // ── Edge comparator ──
    private final float[] cmp0W, cmp0B, cmp1W, cmp1B, cmp3W, cmp3B, cmp5W, cmp5B;

    // ── 5-fold Verifier ensemble ──
    private final float[] cutoffs;
    private final VerifierFold[] folds = new VerifierFold[VERIFIER_FOLDS];

    private record VerifierFold(
            float[] edgeW, float[] edgeB,
            float[] updW, float[] updB, float[] updLnW, float[] updLnB,
            float[] sc0W, float[] sc0B, float[] sc1W, float[] sc1B,
            float[] sc3W, float[] sc3B, float[] sc5W, float[] sc5B) {}

    LearnedSkeletonNet(byte[] weightsBytes) throws IOException {
        Map<String, float[]> t = readWeights(weightsBytes);

        brConv0W = req(t, "branch.patch.0.weight");
        brConv0B = req(t, "branch.patch.0.bias");
        brConv2W = req(t, "branch.patch.2.weight");
        brConv2B = req(t, "branch.patch.2.bias");
        brLin0W = req(t, "branch.readout.0.weight");
        brLin0B = req(t, "branch.readout.0.bias");
        brLn1W = req(t, "branch.readout.1.weight");
        brLn1B = req(t, "branch.readout.1.bias");
        brLin3W = req(t, "branch.readout.3.weight");
        brLin3B = req(t, "branch.readout.3.bias");

        encPath0W = req(t, "encoder.path.0.weight");
        encPath0B = req(t, "encoder.path.0.bias");
        encPath2W = req(t, "encoder.path.2.weight");
        encPath2B = req(t, "encoder.path.2.bias");
        encPath4W = req(t, "encoder.path.4.weight");
        encPath4B = req(t, "encoder.path.4.bias");
        encPath8W = req(t, "encoder.path.8.weight");
        encPath8B = req(t, "encoder.path.8.bias");
        encCtx0W = req(t, "encoder.context.0.weight");
        encCtx0B = req(t, "encoder.context.0.bias");
        encCtx2W = req(t, "encoder.context.2.weight");
        encCtx2B = req(t, "encoder.context.2.bias");
        encLn0W = req(t, "encoder.encoder.0.weight");
        encLn0B = req(t, "encoder.encoder.0.bias");
        encLin1W = req(t, "encoder.encoder.1.weight");
        encLin1B = req(t, "encoder.encoder.1.bias");

        cmp0W = req(t, "edge_cost.compare.0.weight");
        cmp0B = req(t, "edge_cost.compare.0.bias");
        cmp1W = req(t, "edge_cost.compare.1.weight");
        cmp1B = req(t, "edge_cost.compare.1.bias");
        cmp3W = req(t, "edge_cost.compare.3.weight");
        cmp3B = req(t, "edge_cost.compare.3.bias");
        cmp5W = req(t, "edge_cost.compare.5.weight");
        cmp5B = req(t, "edge_cost.compare.5.bias");

        cutoffs = req(t, "verifier.cutoffs");
        for (int f = 0; f < VERIFIER_FOLDS; f++) {
            String p = "verifier." + f + ".";
            folds[f] = new VerifierFold(
                    req(t, p + "edge.0.weight"), req(t, p + "edge.0.bias"),
                    req(t, p + "update.0.weight"), req(t, p + "update.0.bias"),
                    req(t, p + "update.1.weight"), req(t, p + "update.1.bias"),
                    req(t, p + "score.0.weight"), req(t, p + "score.0.bias"),
                    req(t, p + "score.1.weight"), req(t, p + "score.1.bias"),
                    req(t, p + "score.3.weight"), req(t, p + "score.3.bias"),
                    req(t, p + "score.5.weight"), req(t, p + "score.5.bias"));
        }
    }

    /** ShortBranchDetector forward pass: patches [count, 2, 13, 13], geometry [count, 11] -> [count]. */
    float[] runBranch(float[] patches, float[] geometry, int count) {
        float[] out = new float[count];
        float[] scaled = new float[2 * 13 * 13];
        float[] c1 = new float[12 * 13 * 13];
        float[] c2 = new float[16 * 7 * 7];
        float[] state = new float[75];
        float[] h1 = new float[48];
        float[] logit = new float[1];

        for (int i = 0; i < count; i++) {
            int pBase = i * 2 * 13 * 13;
            for (int k = 0; k < scaled.length; k++) scaled[k] = patches[pBase + k] * (1.0F / 255.0F);
            conv2d(scaled, 2, 13, 13, brConv0W, brConv0B, 12, 3, 1, 1, c1);
            geluInPlace(c1);
            conv2d(c1, 12, 13, 13, brConv2W, brConv2B, 16, 3, 2, 1, c2);
            geluInPlace(c2);

            // Quadrant 4x4 mean pooling: a in {0, 3}, b in {0, 3} on 7x7 feature maps.
            for (int ch = 0; ch < 16; ch++) {
                int chBase = ch * 49;
                int q = 0;
                for (int a = 0; a <= 3; a += 3) {
                    for (int b = 0; b <= 3; b += 3) {
                        float sum = 0.0F;
                        for (int dy = 0; dy < 4; dy++) {
                            int row = chBase + (a + dy) * 7 + b;
                            sum += c2[row] + c2[row + 1] + c2[row + 2] + c2[row + 3];
                        }
                        state[ch * 4 + q++] = sum * (1.0F / 16.0F);
                    }
                }
            }
            System.arraycopy(geometry, i * 11, state, 64, 11);
            linear(state, 75, brLin0W, brLin0B, 48, h1);
            layerNormInPlace(h1, brLn1W, brLn1B);
            geluInPlace(h1);
            linear(h1, 48, brLin3W, brLin3B, 1, logit);
            out[i] = logit[0];
        }
        return out;
    }

    /** EdgeEncoder forward pass: paths [n, 2, 8, 33], context [n, 2, 23] -> [n, 2, 80]. */
    float[] runEncoder(float[] paths, float[] context, int edgeCount) {
        int batch = edgeCount * 2;
        float[] out = new float[batch * 80];
        float[] pIn = new float[8 * 33];
        float[] p1 = new float[40 * 33];
        float[] p2 = new float[48 * 33];
        float[] p3 = new float[48 * 33];
        float[] pooled = new float[192];
        float[] a = new float[72];
        float[] ctxIn = new float[23];
        float[] ctxH = new float[40];
        float[] b = new float[32];
        float[] cat = new float[104];
        float[] tok = new float[80];

        for (int idx = 0; idx < batch; idx++) {
            System.arraycopy(paths, idx * 8 * 33, pIn, 0, 8 * 33);
            conv1d(pIn, 8, 33, encPath0W, encPath0B, 40, 5, 2, 1, p1);
            geluInPlace(p1);
            conv1d(p1, 40, 33, encPath2W, encPath2B, 48, 5, 4, 2, p2);
            geluInPlace(p2);
            conv1d(p2, 48, 33, encPath4W, encPath4B, 48, 3, 1, 1, p3);
            geluInPlace(p3);

            // AdaptiveAvgPool1d(4) over length 33: [0..8), [8..17), [16..25), [24..33).
            for (int ch = 0; ch < 48; ch++) {
                int chBase = ch * 33;
                for (int bin = 0; bin < 4; bin++) {
                    int start = (bin * 33) / 4;
                    int end = ((bin + 1) * 33 + 3) / 4;
                    float sum = 0.0F;
                    for (int t = start; t < end; t++) sum += p3[chBase + t];
                    pooled[ch * 4 + bin] = sum / (end - start);
                }
            }
            linear(pooled, 192, encPath8W, encPath8B, 72, a);

            System.arraycopy(context, idx * 23, ctxIn, 0, 23);
            linear(ctxIn, 23, encCtx0W, encCtx0B, 40, ctxH);
            geluInPlace(ctxH);
            linear(ctxH, 40, encCtx2W, encCtx2B, 32, b);

            System.arraycopy(a, 0, cat, 0, 72);
            System.arraycopy(b, 0, cat, 72, 32);
            layerNormInPlace(cat, encLn0W, encLn0B);
            linear(cat, 104, encLin1W, encLin1B, 80, tok);
            geluInPlace(tok);
            System.arraycopy(tok, 0, out, idx * 80, 80);
        }
        return out;
    }

    /** EdgeCompare forward pass: template [n, 2, 80], query [m, 2, 80] -> [n, m]. */
    float[] runEdgeCost(float[] template, int n, float[] query, int m) {
        float[] out = new float[n * m];
        float[] feat = new float[160];
        float[] h1 = new float[80];
        float[] h2 = new float[40];
        float[] logit = new float[1];

        for (int i = 0; i < n; i++) {
            int t0 = (i * 2) * 80;
            int t1 = t0 + 80;
            for (int j = 0; j < m; j++) {
                int q0 = (j * 2) * 80;
                int q1 = q0 + 80;
                float same = 0.5F * (pairLogit(template, t0, query, q0, feat, h1, h2, logit)
                        + pairLogit(template, t1, query, q1, feat, h1, h2, logit));
                float opp = 0.5F * (pairLogit(template, t0, query, q1, feat, h1, h2, logit)
                        + pairLogit(template, t1, query, q0, feat, h1, h2, logit));
                float best = Math.max(same, opp);
                out[i * m + j] = (float) (1.0 - 1.0 / (1.0 + Math.exp(-best)));
            }
        }
        return out;
    }

    private float pairLogit(float[] a, int aOff, float[] b, int bOff,
                            float[] feat, float[] h1, float[] h2, float[] logit) {
        for (int k = 0; k < 80; k++) {
            float av = a[aOff + k];
            float bv = b[bOff + k];
            feat[k] = Math.abs(av - bv);
            feat[80 + k] = av * bv;
        }
        linear(feat, 160, cmp0W, cmp0B, 80, h1);
        layerNormInPlace(h1, cmp1W, cmp1B);
        geluInPlace(h1);
        linear(h1, 80, cmp3W, cmp3B, 40, h2);
        geluInPlace(h2);
        linear(h2, 40, cmp5W, cmp5B, 1, logit);
        return logit[0];
    }

    /** VerifyEnsemble forward pass: info [c, 11], edges [c, n, 38], links [c, 2, n, n], mask [c, n] -> [c, 2]. */
    float[] runVerifier(float[] info, float[] edges, float[] links, float[] mask, int count, int n) {
        float[] out = new float[count * 2];
        float[] state = new float[n * 32];
        float[] updated = new float[n * 32];
        float[] edgeIn = new float[38];
        float[] edgeOut = new float[32];
        float[] updIn = new float[96];
        float[] updOut = new float[32];
        float[] maxVec = new float[32];
        float[] avgVec = new float[32];
        float[] scoreIn = new float[75];
        float[] s1 = new float[48];
        float[] s2 = new float[24];
        float[] logit = new float[1];

        for (int c = 0; c < count; c++) {
            double sumBal = 0.0;
            double sumStr = 0.0;
            int infoBase = c * 11;
            int edgesBase = c * n * 38;
            int linksBase = c * 2 * n * n;
            int maskBase = c * n;

            for (int f = 0; f < VERIFIER_FOLDS; f++) {
                VerifierFold fold = folds[f];
                for (int e = 0; e < n; e++) {
                    System.arraycopy(edges, edgesBase + e * 38, edgeIn, 0, 38);
                    linear(edgeIn, 38, fold.edgeW, fold.edgeB, 32, edgeOut);
                    geluInPlace(edgeOut);
                    System.arraycopy(edgeOut, 0, state, e * 32, 32);
                }

                for (int e = 0; e < n; e++) {
                    System.arraycopy(state, e * 32, updIn, 0, 32);
                    for (int side = 0; side < 2; side++) {
                        int rowBase = linksBase + (side * n + e) * n;
                        float denom = 0.0F;
                        for (int k = 0; k < n; k++) denom += links[rowBase + k];
                        if (denom < 1.0F) denom = 1.0F;
                        float invDenom = 1.0F / denom;
                        int outOff = 32 + side * 32;
                        Arrays.fill(updIn, outOff, outOff + 32, 0.0F);
                        for (int k = 0; k < n; k++) {
                            float w = links[rowBase + k];
                            if (w == 0.0F) continue;
                            float scaledW = w * invDenom;
                            int kBase = k * 32;
                            for (int d = 0; d < 32; d++) updIn[outOff + d] += scaledW * state[kBase + d];
                        }
                    }
                    linear(updIn, 96, fold.updW, fold.updB, 32, updOut);
                    layerNormInPlace(updOut, fold.updLnW, fold.updLnB);
                    geluInPlace(updOut);
                    int eBase = e * 32;
                    for (int d = 0; d < 32; d++) updated[eBase + d] = state[eBase + d] + updOut[d];
                }

                Arrays.fill(maxVec, Float.NEGATIVE_INFINITY);
                Arrays.fill(avgVec, 0.0F);
                float validCount = 0.0F;
                for (int e = 0; e < n; e++) {
                    if (mask[maskBase + e] <= 0.5F) continue;
                    validCount += 1.0F;
                    int eBase = e * 32;
                    for (int d = 0; d < 32; d++) {
                        float v = updated[eBase + d];
                        if (v > maxVec[d]) maxVec[d] = v;
                        avgVec[d] += v;
                    }
                }
                if (validCount > 0.0F) {
                    float inv = 1.0F / validCount;
                    for (int d = 0; d < 32; d++) avgVec[d] *= inv;
                }

                System.arraycopy(info, infoBase, scoreIn, 0, 11);
                System.arraycopy(maxVec, 0, scoreIn, 11, 32);
                System.arraycopy(avgVec, 0, scoreIn, 43, 32);
                linear(scoreIn, 75, fold.sc0W, fold.sc0B, 48, s1);
                layerNormInPlace(s1, fold.sc1W, fold.sc1B);
                geluInPlace(s1);
                linear(s1, 48, fold.sc3W, fold.sc3B, 24, s2);
                geluInPlace(s2);
                linear(s2, 24, fold.sc5W, fold.sc5B, 1, logit);

                sumBal += logit[0] - cutoffs[f * 2];
                sumStr += logit[0] - cutoffs[f * 2 + 1];
            }

            out[2 * c] = (float) (sumBal / VERIFIER_FOLDS);
            out[2 * c + 1] = (float) (sumStr / VERIFIER_FOLDS);
        }
        return out;
    }

    // ── Primitive math ops ──

    private static void linear(float[] in, int inDim, float[] weight, float[] bias, int outDim, float[] out) {
        for (int o = 0; o < outDim; o++) {
            int row = o * inDim;
            float sum = bias[o];
            for (int i = 0; i < inDim; i++) sum += in[i] * weight[row + i];
            out[o] = sum;
        }
    }

    private static void layerNormInPlace(float[] x, float[] gamma, float[] beta) {
        int n = x.length;
        double mean = 0.0;
        for (float v : x) mean += v;
        mean /= n;
        double var = 0.0;
        for (float v : x) {
            double d = v - mean;
            var += d * d;
        }
        var /= n;
        float invStd = (float) (1.0 / Math.sqrt(var + LAYER_NORM_EPS));
        float fMean = (float) mean;
        for (int i = 0; i < n; i++) {
            x[i] = (x[i] - fMean) * invStd * gamma[i] + beta[i];
        }
    }

    private static void geluInPlace(float[] x) {
        for (int i = 0; i < x.length; i++) {
            double v = x[i];
            x[i] = (float) (0.5 * v * (1.0 + erf(v * SQRT_2_INV)));
        }
    }

    /** Abramowitz & Stegun 7.1.26 erf approximation (max error < 1.5e-7). */
    private static double erf(double x) {
        double sign = x < 0.0 ? -1.0 : 1.0;
        double ax = Math.abs(x);
        double t = 1.0 / (1.0 + 0.3275911 * ax);
        double y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t
                - 0.284496736) * t + 0.254829592) * t * Math.exp(-ax * ax);
        return sign * y;
    }

    private static void conv1d(float[] in, int inCh, int len, float[] weight, float[] bias,
                               int outCh, int kernel, int pad, int dilation, float[] out) {
        for (int oc = 0; oc < outCh; oc++) {
            int outBase = oc * len;
            float b = bias[oc];
            Arrays.fill(out, outBase, outBase + len, b);
            int wOcBase = oc * inCh * kernel;
            for (int ic = 0; ic < inCh; ic++) {
                int inBase = ic * len;
                int wBase = wOcBase + ic * kernel;
                for (int k = 0; k < kernel; k++) {
                    float w = weight[wBase + k];
                    int offset = k * dilation - pad;
                    int tStart = Math.max(0, -offset);
                    int tEnd = Math.min(len, len - offset);
                    for (int t = tStart; t < tEnd; t++) {
                        out[outBase + t] += in[inBase + t + offset] * w;
                    }
                }
            }
        }
    }

    private static void conv2d(float[] in, int inCh, int h, int w, float[] weight, float[] bias,
                               int outCh, int kernel, int stride, int pad, float[] out) {
        int outH = (h + 2 * pad - kernel) / stride + 1;
        int outW = (w + 2 * pad - kernel) / stride + 1;
        for (int oc = 0; oc < outCh; oc++) {
            int outBase = oc * outH * outW;
            float b = bias[oc];
            Arrays.fill(out, outBase, outBase + outH * outW, b);
            int wOcBase = oc * inCh * kernel * kernel;
            for (int ic = 0; ic < inCh; ic++) {
                int inBase = ic * h * w;
                int wIcBase = wOcBase + ic * kernel * kernel;
                for (int oy = 0; oy < outH; oy++) {
                    int iyBase = oy * stride - pad;
                    int outRow = outBase + oy * outW;
                    for (int ox = 0; ox < outW; ox++) {
                        int ixBase = ox * stride - pad;
                        float acc = 0.0F;
                        for (int ky = 0; ky < kernel; ky++) {
                            int iy = iyBase + ky;
                            if (iy < 0 || iy >= h) continue;
                            int inRow = inBase + iy * w;
                            int wRow = wIcBase + ky * kernel;
                            for (int kx = 0; kx < kernel; kx++) {
                                int ix = ixBase + kx;
                                if (ix < 0 || ix >= w) continue;
                                acc += in[inRow + ix] * weight[wRow + kx];
                            }
                        }
                        out[outRow + ox] += acc;
                    }
                }
            }
        }
    }

    private static Map<String, float[]> readWeights(byte[] bytes) throws IOException {
        try (DataInputStream in = new DataInputStream(new BufferedInputStream(new ByteArrayInputStream(bytes)))) {
            if (in.readByte() != 'G' || in.readByte() != 'Y' || in.readByte() != 'M' || in.readByte() != 'L') {
                throw new IOException("Invalid learned skeleton weights header");
            }
            int version = in.readInt();
            if (version != 1) throw new IOException("Unsupported learned skeleton weights version " + version);
            int count = in.readInt();
            Map<String, float[]> map = new HashMap<>(count * 2);
            for (int i = 0; i < count; i++) {
                String name = in.readUTF();
                int ndims = in.readInt();
                for (int d = 0; d < ndims; d++) in.readInt();
                int len = in.readInt();
                float[] data = new float[len];
                for (int k = 0; k < len; k++) data[k] = in.readFloat();
                map.put(name, data);
            }
            return map;
        }
    }

    private static float[] req(Map<String, float[]> map, String key) throws IOException {
        float[] value = map.get(key);
        if (value == null) throw new IOException("Missing weight tensor: " + key);
        return value;
    }
}
