/* LAME выбирает векторные функции через __builtin_cpu_supports, а она читает
 * __cpu_model из libgcc или compiler-rt. У zig для manylinux2014 и у rustc для
 * macOS x86_64 его нет, и помощник не собирается (#232). Определение слабое:
 * есть настоящее - берётся оно, нет - LAME считает, что AVX2 нет, и кодирует
 * на SSE2. */
struct cpu_model {
    unsigned int vendor;
    unsigned int type;
    unsigned int subtype;
    unsigned int features[1];
};

__attribute__((weak)) struct cpu_model __cpu_model;
