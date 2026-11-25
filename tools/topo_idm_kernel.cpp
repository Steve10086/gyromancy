// Standalone Keysers et al. IDM: 3x3 Sobel-gradient context, bounded local
// search, independent minimum per query pixel. No model or template training.
#include <algorithm>
#include <cstdint>
#include <thread>
#include <vector>

namespace {
constexpr int S = 32, C = 18, P = S * S;

float distance(const int16_t* a, const int16_t* b, int w) {
    int64_t total = 0;
    for (int y = 0; y < S; ++y) for (int x = 0; x < S; ++x) {
        const int16_t* av = a + (y*S+x)*C;
        int best = INT32_MAX;
        for (int yy = std::max(0,y-w); yy <= std::min(S-1,y+w); ++yy)
            for (int xx = std::max(0,x-w); xx <= std::min(S-1,x+w); ++xx) {
                const int16_t* bv = b + (yy*S+xx)*C;
                int d = 0;
                for (int k = 0; k < C; ++k) {
                    const int delta = int(av[k])-int(bv[k]);
                    d += delta * delta;
                }
                best = std::min(best,d);
            }
        total += best;
    }
    return float(total);
}
}

extern "C" __declspec(dllexport)
void idm_scores(const int16_t* queries, int nq, const int16_t* templates,
                int nt, int radius, int threads, float* out) {
    auto run = [&](int first, int last) {
        for (int i = first; i < last; ++i)
            for (int j = 0; j < nt; ++j)
                out[i*nt+j] = distance(queries+i*P*C, templates+j*P*C, radius);
    };
    threads = std::max(1,std::min(threads,nq));
    std::vector<std::thread> workers;
    for (int t = 1; t < threads; ++t)
        workers.emplace_back(run,nq*t/threads,nq*(t+1)/threads);
    run(0,nq/threads);
    for (auto& worker : workers) worker.join();
}
