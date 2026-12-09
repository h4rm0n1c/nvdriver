#include <cuda.h>
#include <time.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

constexpr unsigned block_size = 128;
constexpr unsigned blocks = 64;
constexpr unsigned lanes = block_size * blocks;
constexpr unsigned pattern_multiplier = 1664525;
constexpr unsigned pattern_offset = 1013904223;
constexpr unsigned fma_iterations = 16384;
constexpr unsigned clock_cycles = 20000000;
constexpr unsigned mib = 1024 * 1024;

void check(CUresult status, const char *operation) {
    if (status == CUDA_SUCCESS)
        return;
    const char *name = nullptr;
    cuGetErrorName(status, &name);
    std::fprintf(stderr, "%s: %s (%d)\n", operation, name ? name : "CUDA error", status);
    std::exit(1);
}

#define CUDA(call) check((call), #call)

double now() {
    timespec stamp{};
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &stamp)) {
        std::perror("clock_gettime");
        std::exit(1);
    }
    return stamp.tv_sec + stamp.tv_nsec * 1e-9;
}

void launch(CUfunction function, unsigned grid, unsigned block, void **args) {
    CUDA(cuLaunchKernel(function, grid, 1, 1, block, 1, 1, 0, nullptr, args, nullptr));
}

double timed(CUfunction function, unsigned grid, unsigned block,
             void **args, unsigned repeats = 1) {
    const double start = now();
    for (unsigned i = 0; i < repeats; ++i)
        launch(function, grid, block, args);
    CUDA(cuCtxSynchronize());
    return (now() - start) / repeats;
}

CUfunction kernel(CUmodule module, const char *name) {
    CUfunction result;
    CUDA(cuModuleGetFunction(&result, module, name));
    return result;
}

void report(const char *metric, const char *kind, unsigned bytes,
            unsigned stride, unsigned sample, double seconds, double value) {
    std::printf("%s,%s,%u,%u,%u,%.9f,%.4f\n",
                metric, kind, bytes, stride, sample, seconds, value);
}

void compute(CUmodule module, CUdeviceptr out) {
    const auto fma = kernel(module, "fma_probe");
    const auto clock = kernel(module, "clock_probe");
    auto iterations = fma_iterations;
    auto target = clock_cycles;
    float factor = 0.9999f;
    float addend = 0.03125f;
    void *fma_args[] = {&out, &iterations, &factor, &addend};
    void *clock_args[] = {&out, &target};
    std::vector<float> result(lanes), expected(32);
    for (unsigned lane = 0; lane < expected.size(); ++lane) {
        for (unsigned i = 0; i < 8; ++i) {
            float value = float(lane + i) + 1.0f;
            for (unsigned j = 0; j < iterations; ++j)
                value = std::fma(value, factor, addend);
            expected[lane] += value;
        }
    }
    timed(fma, blocks, block_size, fma_args, 16);
    for (unsigned sample = 0; sample < 5; ++sample) {
        const double seconds = timed(fma, blocks, block_size, fma_args, 16);
        CUDA(cuMemcpyDtoH(result.data(), out, result.size() * sizeof(float)));
        for (unsigned lane = 0; lane < result.size(); ++lane) {
            if (result[lane] != expected[lane & 31]) {
                std::fprintf(stderr, "FMA result mismatch at lane %u\n", lane);
                std::exit(1);
            }
        }
        report("gflops", "device", 0, 0, sample, seconds,
               2.0 * iterations * 8 * lanes / seconds / 1e9);

        CUDA(cuCtxSynchronize());
        const double clock_seconds = timed(clock, 1, 1, clock_args);
        unsigned long long observed;
        CUDA(cuMemcpyDtoH(&observed, out, sizeof(observed)));
        if (observed < target || observed > target * 2ull) {
            std::fprintf(stderr, "SM cycle measurement out of range: %llu\n", observed);
            std::exit(1);
        }
        report("sm_mhz", "device", 0, 0, sample, clock_seconds,
               observed / clock_seconds / 1e6);
    }
}

void verify_sum(CUdeviceptr out, uint64_t slots, unsigned word_stride,
                unsigned visits = 1) {
    std::vector<unsigned> values(lanes);
    CUDA(cuMemcpyDtoH(values.data(), out, values.size() * sizeof(unsigned)));
    unsigned actual = 0;
    for (unsigned value : values)
        actual += value;
    const unsigned expected = visits *
        (unsigned(slots * (slots - 1) / 2) * word_stride * pattern_multiplier +
         unsigned(slots) * pattern_offset);
    if (actual != expected) {
        std::fprintf(stderr, "Read checksum mismatch: %08x expected %08x\n", actual, expected);
        std::exit(1);
    }
}

void memory(CUmodule module, CUdeviceptr out, bool managed, bool sparse_pass) {
    const char *kind = managed ? "managed" : "device";
    const auto fill = kernel(module, "fill_words");
    const auto contiguous = kernel(module, "contiguous_read");
    const auto sparse = kernel(module, "sparse_read");

    for (unsigned bytes : {64 * mib, 1024 * mib}) {
        CUdeviceptr words;
        if (managed) {
            const auto status = cuMemAllocManaged(&words, bytes, CU_MEM_ATTACH_GLOBAL);
            if (status == CUDA_ERROR_NOT_SUPPORTED) {
                std::printf("# managed allocation returned CUDA_ERROR_NOT_SUPPORTED\n");
                return;
            }
            check(status, "cuMemAllocManaged");
        } else {
            CUDA(cuMemAlloc(&words, bytes));
        }
        std::printf("# allocation=%s bytes=%u va=0x%llx\n", kind, bytes,
                    static_cast<unsigned long long>(words));
        // First touch is a GPU write. Never map or touch the payload from the CPU.
        unsigned word_count = bytes / sizeof(unsigned);
        void *fill_args[] = {&words, &word_count};
        timed(fill, blocks, block_size, fill_args);
        unsigned vector_count = bytes / (4 * sizeof(unsigned));
        void *contiguous_args[] = {&words, &vector_count, &out};
        timed(contiguous, blocks, block_size, contiguous_args);
        for (unsigned sample = 0; sample < 5; ++sample) {
            const double seconds = timed(contiguous, blocks, block_size, contiguous_args, 8);
            verify_sum(out, word_count, 1);
            report("read_gb_s", kind, bytes, 0, sample, seconds, bytes / seconds / 1e9);
        }

        for (unsigned stride_bytes : {4096u, 131072u}) {
            if (!sparse_pass)
                break;
            unsigned stride = stride_bytes / sizeof(unsigned);
            unsigned reads = bytes / stride_bytes;
            unsigned slot_mask = reads - 1;
            void *sparse_args[] = {&words, &reads, &slot_mask, &stride, &out};
            timed(sparse, blocks, block_size, sparse_args);
            for (unsigned sample = 0; sample < 5; ++sample) {
                const double seconds = timed(sparse, blocks, block_size, sparse_args, 64);
                verify_sum(out, reads, stride);
                report("sparse_mreads_s", kind, bytes, stride_bytes, sample,
                       seconds, reads / seconds / 1e6);
            }
        }
        CUDA(cuMemFree(words));
    }
}

void sweep(CUmodule module, CUdeviceptr out) {
    constexpr unsigned bytes = 1024 * mib;
    constexpr unsigned sample_count = 5;
    unsigned loads = 262144;
    auto fill = kernel(module, "fill_words");
    auto sparse = kernel(module, "sparse_read");
    CUdeviceptr words;
    CUDA(cuMemAlloc(&words, bytes));
    auto word_count = bytes / unsigned(sizeof(unsigned));
    void *fill_args[] = {&words, &word_count};
    timed(fill, blocks, block_size, fill_args);
    std::printf("# allocation=device bytes=%u va=0x%llx loads_per_kernel=%u\n",
                bytes, static_cast<unsigned long long>(words), loads);

    for (unsigned sample = 0; sample < sample_count; ++sample) {
        for (unsigned slot_index = 0; slot_index <= 13; ++slot_index) {
            // Alternate sweep direction to reduce bias from heating or clock ramp.
            const unsigned shift = sample % 2 ? 13 - slot_index : slot_index;
            const unsigned slots = 32u << shift;
            unsigned slot_mask = slots - 1;
            for (const unsigned stride_bytes : {32u, 4096u, 131072u}) {
                if (slots > bytes / stride_bytes)
                    continue;
                unsigned stride = stride_bytes / sizeof(unsigned);
                void *args[] = {&words, &loads, &slot_mask, &stride, &out};
                timed(sparse, blocks, block_size, args);
                const double seconds = timed(sparse, blocks, block_size, args, 4);
                verify_sum(out, slots, stride, loads / slots);
                report("sweep_mreads_s", "device", slots * stride_bytes, stride_bytes,
                       sample, seconds, loads / seconds / 1e6);
            }
        }
    }
    CUDA(cuMemFree(words));
}

int main(int argc, char **argv) {
    if (argc != 3 || (std::strcmp(argv[2], "compute") && std::strcmp(argv[2], "device") &&
                      std::strcmp(argv[2], "managed") && std::strcmp(argv[2], "sweep") &&
                      std::strcmp(argv[2], "contiguous"))) {
        std::fprintf(stderr, "Usage: %s KERNEL.cubin compute|device|contiguous|managed|sweep\n", argv[0]);
        return 2;
    }
    std::setvbuf(stdout, nullptr, _IOLBF, 0);
    CUDA(cuInit(0));
    CUdevice dev;
    CUDA(cuDeviceGetByPCIBusId(&dev, "0000:0a:00.0"));
    int major, minor, managed, concurrent;
    CUDA(cuDeviceGetAttribute(&major, CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR, dev));
    CUDA(cuDeviceGetAttribute(&minor, CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR, dev));
    CUDA(cuDeviceGetAttribute(&managed, CU_DEVICE_ATTRIBUTE_MANAGED_MEMORY, dev));
    CUDA(cuDeviceGetAttribute(&concurrent, CU_DEVICE_ATTRIBUTE_CONCURRENT_MANAGED_ACCESS, dev));
    std::printf("# sm=%d%d managed=%d concurrent_managed=%d\n", major, minor, managed, concurrent);
    if (major != 5 || minor != 0)
        return 2;
    const char *context_mode = std::getenv("GM107_CONTEXT");
    const bool explicit_context = context_mode && std::strcmp(context_mode, "explicit") == 0;
    CUcontext context;
    if (explicit_context) {
        CUDA(cuCtxCreate(&context, 0, dev));
    } else {
        CUDA(cuDevicePrimaryCtxRetain(&context, dev));
        CUDA(cuCtxSetCurrent(context));
    }
    CUmodule module;
    CUDA(cuModuleLoad(&module, argv[1]));
    CUdeviceptr out;
    CUDA(cuMemAlloc(&out, lanes * sizeof(unsigned)));
    std::puts("metric,allocation,bytes,stride,sample,seconds,value");
    if (std::strcmp(argv[2], "compute") == 0) {
        compute(module, out);
    } else if (std::strcmp(argv[2], "sweep") == 0) {
        sweep(module, out);
    } else if (std::strcmp(argv[2], "managed") == 0 && !managed) {
        std::puts("# device reports no managed allocation support");
    } else {
        // contiguous: device allocations, contiguous reads only (no sparse pass).
        memory(module, out, std::strcmp(argv[2], "managed") == 0,
               std::strcmp(argv[2], "contiguous") != 0);
    }
    CUDA(cuMemFree(out));
    CUDA(cuModuleUnload(module));
    if (explicit_context) {
        CUDA(cuCtxDestroy(context));
    } else {
        CUDA(cuDevicePrimaryCtxRelease(dev));
    }
}
