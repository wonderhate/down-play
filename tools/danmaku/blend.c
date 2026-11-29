#include <emmintrin.h>
#include <stdint.h>
#include <string.h>

typedef struct {
    const uint32_t *pixels;
    int stride;
    int width;
    int height;
    int left;
    int top;
} Sprite;

static int min(int left, int right)
{
    return left < right ? left : right;
}

static int max(int left, int right)
{
    return left > right ? left : right;
}

static uint32_t scale_pixel(uint32_t pixel, unsigned factor)
{
    uint32_t low = (pixel & 0x00ff00ff) * factor + 0x00800080;
    uint32_t high = ((pixel >> 8) & 0x00ff00ff) * factor + 0x00800080;
    low = (low + ((low >> 8) & 0x00ff00ff)) >> 8;
    high = high + ((high >> 8) & 0x00ff00ff);
    return (low & 0x00ff00ff) | (high & 0xff00ff00);
}

static __m128i scale_channels(__m128i channels, __m128i factors)
{
    __m128i weighted = _mm_mullo_epi16(channels, factors);
    weighted = _mm_add_epi16(weighted, _mm_set1_epi16(128));
    return _mm_srli_epi16(_mm_add_epi16(weighted, _mm_srli_epi16(weighted, 8)), 8);
}

static __m128i inverse_alpha(__m128i unpacked)
{
    __m128i alpha = _mm_shufflelo_epi16(unpacked, _MM_SHUFFLE(3, 3, 3, 3));
    alpha = _mm_shufflehi_epi16(alpha, _MM_SHUFFLE(3, 3, 3, 3));
    return _mm_xor_si128(alpha, _mm_set1_epi16(255));
}

static __m128i scale_by_inverse_alpha(__m128i pixels, __m128i source)
{
    const __m128i zero = _mm_setzero_si128();
    __m128i low = scale_channels(_mm_unpacklo_epi8(pixels, zero),
                                 inverse_alpha(_mm_unpacklo_epi8(source, zero)));
    __m128i high = scale_channels(_mm_unpackhi_epi8(pixels, zero),
                                  inverse_alpha(_mm_unpackhi_epi8(source, zero)));
    return _mm_packus_epi16(low, high);
}

static void blend_row(uint32_t *target, const uint32_t *source, int width)
{
    const __m128i zero = _mm_setzero_si128();
    const __m128i opaque = _mm_set1_epi32(255);
    int column = 0;
    for (; column + 4 <= width; column += 4) {
        __m128i front = _mm_loadu_si128((const __m128i *)(source + column));
        __m128i alpha = _mm_srli_epi32(front, 24);
        if (_mm_movemask_epi8(_mm_cmpeq_epi32(alpha, zero)) == 0xffff)
            continue;
        if (_mm_movemask_epi8(_mm_cmpeq_epi32(alpha, opaque)) != 0xffff) {
            __m128i back = _mm_loadu_si128((const __m128i *)(target + column));
            front = _mm_adds_epu8(front, scale_by_inverse_alpha(back, front));
        }
        _mm_storeu_si128((__m128i *)(target + column), front);
    }
    for (; column < width; ++column) {
        unsigned alpha = source[column] >> 24;
        if (alpha != 0)
            target[column] = source[column] + scale_pixel(target[column], 255 - alpha);
    }
}

static void apply_opacity(uint32_t *target, const uint32_t *mask, int width, unsigned opacity)
{
    const __m128i zero = _mm_setzero_si128();
    const __m128i alpha = _mm_set1_epi16((short)opacity);
    int column = 0;
    for (; column + 4 <= width; column += 4) {
        __m128i pixels = _mm_loadu_si128((const __m128i *)(target + column));
        if (mask) {
            __m128i cover = _mm_loadu_si128((const __m128i *)(mask + column));
            pixels = scale_by_inverse_alpha(pixels, cover);
        }
        if (opacity < 255) {
            __m128i low = scale_channels(_mm_unpacklo_epi8(pixels, zero), alpha);
            __m128i high = scale_channels(_mm_unpackhi_epi8(pixels, zero), alpha);
            pixels = _mm_packus_epi16(low, high);
        }
        _mm_storeu_si128((__m128i *)(target + column), pixels);
    }
    for (; column < width; ++column) {
        uint32_t pixel = target[column];
        if (mask)
            pixel = scale_pixel(pixel, 255 - (mask[column] >> 24));
        target[column] = scale_pixel(pixel, opacity);
    }
}

__declspec(dllexport) void downplay_blend(
    uint32_t *target, int width, int height, int left, int top,
    const Sprite *sprites, int count, const uint32_t *mask, int mask_stride, unsigned opacity)
{
    memset(target, 0, (size_t)width * height * sizeof(*target));
    for (int index = 0; index < count; ++index) {
        const Sprite *sprite = sprites + index;
        int start_x = max(left, sprite->left);
        int end_x = min(left + width, sprite->left + sprite->width);
        if (start_x >= end_x)
            continue;
        int start_y = max(top, sprite->top);
        int end_y = min(top + height, sprite->top + sprite->height);
        for (int row = start_y; row < end_y; ++row) {
            const uint32_t *source = sprite->pixels +
                (row - sprite->top) * sprite->stride + start_x - sprite->left;
            uint32_t *dest = target + (row - top) * width + start_x - left;
            blend_row(dest, source, end_x - start_x);
        }
    }
    if (mask || opacity < 255) {
        for (int row = 0; row < height; ++row) {
            const uint32_t *cover = mask ? mask + (top + row) * mask_stride + left : NULL;
            apply_opacity(target + row * width, cover, width, opacity);
        }
    }
}
