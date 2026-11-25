/* Direct distance-field raster, matching the post-training vector renderer. */
#include <math.h>
#include <stddef.h>
#include <stdint.h>

#ifdef _WIN32
__declspec(dllexport)
#endif
void bq_raster(const double *segments, int n, int size, double width,
               uint8_t *output) {
    for (int iy = 0; iy < size; ++iy) {
        double y = (double)iy + 0.5;
        for (int ix = 0; ix < size; ++ix) {
            double x = (double)ix + 0.5;
            double best = INFINITY;
            for (int i = 0; i < n; ++i) {
                const double *s = segments + 4 * i;
                double vx = s[2] - s[0], vy = s[3] - s[1];
                double den = vx * vx + vy * vy;
                double t = den == 0.0 ? 0.0 : ((x - s[0]) * vx + (y - s[1]) * vy) / den;
                if (t < 0.0) t = 0.0;
                if (t > 1.0) t = 1.0;
                double dx = x - (s[0] + t * vx), dy = y - (s[1] + t * vy);
                double distance = dx * dx + dy * dy;
                if (distance < best) best = distance;
            }
            double coverage = width / 2.0 + 0.5 - sqrt(best);
            if (coverage < 0.0) coverage = 0.0;
            if (coverage > 1.0) coverage = 1.0;
            output[iy * size + ix] = (float)coverage >= 0.5f ? 0 : 255;
        }
    }
}
