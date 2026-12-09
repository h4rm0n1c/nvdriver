#include <cuda_runtime.h>

constexpr unsigned pattern_multiplier = 1664525;
constexpr unsigned pattern_offset = 1013904223;

extern "C" __global__ void clock_probe(unsigned long long *cycles, unsigned target) {
    const auto start = clock64();
    unsigned long long elapsed;
    do {
        elapsed = clock64() - start;
    } while (elapsed < target);
    *cycles = elapsed;
}

extern "C" __global__ void fma_probe(float *out, unsigned iterations, float factor,
                                     float addend) {
    const unsigned lane = blockIdx.x * blockDim.x + threadIdx.x;
    float values[8];
#pragma unroll
    for (unsigned i = 0; i < 8; ++i)
        values[i] = float((lane & 31) + i) + 1.0f;
    for (unsigned j = 0; j < iterations; ++j) {
#pragma unroll
        for (unsigned i = 0; i < 8; ++i)
            values[i] = __fmaf_rn(values[i], factor, addend);
    }
    float sum = 0;
#pragma unroll
    for (unsigned i = 0; i < 8; ++i)
        sum += values[i];
    out[lane] = sum;
}

extern "C" __global__ void fill_words(unsigned *words, unsigned count) {
    for (unsigned i = blockIdx.x * blockDim.x + threadIdx.x;
         i < count; i += gridDim.x * blockDim.x)
        words[i] = i * pattern_multiplier + pattern_offset;
}

extern "C" __global__ void contiguous_read(const uint4 *words, unsigned count,
                                           unsigned *out) {
    const unsigned lane = blockIdx.x * blockDim.x + threadIdx.x;
    uint4 sums{};
    for (unsigned i = lane; i < count; i += gridDim.x * blockDim.x) {
        const uint4 v = words[i];
        sums.x += v.x;
        sums.y += v.y;
        sums.z += v.z;
        sums.w += v.w;
    }
    out[lane] = sums.x + sums.y + sums.z + sums.w;
}

extern "C" __global__ void sparse_read(const unsigned *words, unsigned loads,
                                       unsigned slot_mask, unsigned stride,
                                       unsigned *out) {
    const unsigned lane = blockIdx.x * blockDim.x + threadIdx.x;
    unsigned sum = 0;
    for (unsigned i = lane; i < loads; i += gridDim.x * blockDim.x) {
        // Odd multiplier permutes a power-of-two number of slots.
        const unsigned slot = (i * 0x9e3779b1u) & slot_mask;
        unsigned value;
        asm volatile("ld.global.cg.u32 %0, [%1];"
                     : "=r"(value) : "l"(words + slot * stride));
        sum += value;
    }
    out[lane] = sum;
}

