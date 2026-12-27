/**
 * @file lv_pte.c
 *
 * Portable Type Engine font adapter
 *
 * The PTE rasterizer is derived from portable-type-engine:
 * Copyright (c) 2015, Matt Pyne
 * SPDX-License-Identifier: BSD-3-Clause
 */

/*********************
 *      INCLUDES
 *********************/
#include "lv_pte.h"

#include <limits.h>

/**********************
 *      TYPEDEFS
 **********************/

typedef struct {
    const pte_base_font * src;
    int32_t size;
    uint32_t last_metrics_code;
    int32_t last_metrics_ofs_x;
    int32_t last_metrics_ofs_y;
    int32_t last_metrics_box_w;
    int32_t last_metrics_box_h;
} pte_font_dsc_t;

typedef struct {
    uint8_t * bitmap;
    uint32_t stride;
    int32_t width;
    int32_t height;
    bool measure;
    int32_t min_x;
    int32_t min_y;
    int32_t max_x;
    int32_t max_y;
} pte_render_ctx_t;

/**********************
 *  STATIC PROTOTYPES
 **********************/

static bool pte_get_glyph_dsc_cb(const lv_font_t * font, lv_font_glyph_dsc_t * dsc, uint32_t letter,
                                 uint32_t next);
static const void * pte_get_glyph_bitmap_cb(lv_font_glyph_dsc_t * dsc, lv_draw_buf_t * draw_buf);
static const pte_glyph * find_glyph(const pte_base_font * src, uint32_t code);
static int32_t find_kern(const pte_base_font * src, const pte_glyph * first, uint32_t second_code);
static void measure_glyph(pte_font_dsc_t * dsc, const pte_glyph * glyph);
static void draw_glyph(const pte_font_dsc_t * dsc, const pte_glyph * glyph, int32_t x, int32_t y,
                       pte_render_ctx_t * ctx);
#if LVGL_VERSION_MAJOR > 9 || (LVGL_VERSION_MAJOR == 9 && LVGL_VERSION_MINOR >= 5)
static lv_font_t * pte_font_create_cb(const lv_font_info_t * info, const void * src);
static void pte_font_delete_cb(lv_font_t * font);
#endif

/**********************
 *  GLOBAL VARIABLES
 **********************/

#if LVGL_VERSION_MAJOR > 9 || (LVGL_VERSION_MAJOR == 9 && LVGL_VERSION_MINOR >= 5)
const lv_font_class_t lv_pte_font_class = {
    .create_cb = pte_font_create_cb,
    .delete_cb = pte_font_delete_cb,
};
#endif

/**********************
 *   GLOBAL FUNCTIONS
 **********************/

lv_font_t * lv_pte_create(const pte_base_font * src, int32_t font_size)
{
    lv_font_t * font = lv_malloc_zeroed(sizeof(lv_font_t));
    if(font == NULL) return NULL;
    if(!lv_pte_init(font, src, font_size)) {
        lv_free(font);
        return NULL;
    }

    return font;
}

bool lv_pte_init(lv_font_t * font, const pte_base_font * src, int32_t font_size)
{
    LV_ASSERT_NULL(font);
    LV_ASSERT_NULL(src);

    if(font == NULL || src == NULL || src->m_data == NULL || src->m_gylphs == NULL ||
       src->m_number_glyphs == 0 || src->m_size <= 0 || font_size <= 0) {
        LV_LOG_ERROR("invalid PTE font source or size");
        return false;
    }

    pte_font_dsc_t * dsc = lv_malloc_zeroed(sizeof(pte_font_dsc_t));
    if(dsc == NULL) return false;

    lv_memzero(font, sizeof(*font));
    dsc->src = src;
    dsc->last_metrics_code = UINT32_MAX;
    font->dsc = dsc;
    font->get_glyph_dsc = pte_get_glyph_dsc_cb;
    font->get_glyph_bitmap = pte_get_glyph_bitmap_cb;
    font->subpx = LV_FONT_SUBPX_NONE;
    font->kerning = LV_FONT_KERNING_NORMAL;
    font->underline_position = -1;
    font->underline_thickness = 1;
    lv_pte_set_size(font, font_size);
    return true;
}

void lv_pte_set_size(lv_font_t * font, int32_t font_size)
{
    LV_ASSERT_NULL(font);
    if(font == NULL || font_size <= 0) {
        LV_LOG_ERROR("invalid PTE font size");
        return;
    }

    pte_font_dsc_t * dsc = (pte_font_dsc_t *)font->dsc;
    dsc->size = font_size;
    dsc->last_metrics_code = UINT32_MAX;
    font->line_height = (dsc->src->m_line_height * font_size) / dsc->src->m_size;
    font->base_line = font->line_height - (dsc->src->m_baseline * font_size) / dsc->src->m_size;
}

void lv_pte_destroy(lv_font_t * font)
{
    if(font == NULL) return;
    lv_pte_deinit(font);
    lv_free(font);
}

void lv_pte_deinit(lv_font_t * font)
{
    if(font == NULL) return;
    lv_free((void *)font->dsc);
    lv_memzero(font, sizeof(*font));
}

/**********************
 *   STATIC FUNCTIONS
 **********************/

static int32_t scale_value(const pte_font_dsc_t * dsc, int32_t value)
{
    return (value * dsc->size) / dsc->src->m_size;
}

#if LVGL_VERSION_MAJOR > 9 || (LVGL_VERSION_MAJOR == 9 && LVGL_VERSION_MINOR >= 5)
static lv_font_t * pte_font_create_cb(const lv_font_info_t * info, const void * src)
{
    lv_font_t * font = lv_pte_create(src, info->size);
    if(font != NULL) font->kerning = info->kerning;
    return font;
}

static void pte_font_delete_cb(lv_font_t * font)
{
    lv_pte_destroy(font);
}
#endif

static int32_t scale_box(const pte_font_dsc_t * dsc, int32_t value)
{
    if(value <= 0) return 0;
    return (value * dsc->size + dsc->src->m_size - 1) / dsc->src->m_size;
}

static const pte_glyph * find_glyph(const pte_base_font * src, uint32_t code)
{
    int32_t low = 0;
    int32_t high = (int32_t)src->m_number_glyphs - 1;
    while(low <= high) {
        int32_t mid = low + (high - low) / 2;
        if(src->m_gylphs[mid].code == (int)code) return &src->m_gylphs[mid];
        if(src->m_gylphs[mid].code < (int)code) low = mid + 1;
        else high = mid - 1;
    }
    return NULL;
}

static int32_t compact_kern_amount(pte_compact_kern_entry entry)
{
    uint32_t amount = entry >> 8;
    return amount < 0x80U ? (int32_t)amount : (int32_t)amount - 0x100;
}

static int32_t find_kern(const pte_base_font * src, const pte_glyph * first, uint32_t second_code)
{
    if(first == NULL || src->m_glyph_kern_rows == NULL || src->m_kern_rows == NULL ||
       src->m_kern_entries == NULL) return 0;

    const pte_glyph * second = find_glyph(src, second_code);
    if(second == NULL) return 0;
    uint32_t second_index = (uint32_t)(second - src->m_gylphs);

    if(src->m_kern_format == PTE_KERN_FORMAT_COMPACT) {
        const uint8_t * glyph_rows = (const uint8_t *)src->m_glyph_kern_rows;
        const uint16_t * row_offsets = (const uint16_t *)src->m_kern_rows;
        const pte_compact_kern_entry * entries =
            (const pte_compact_kern_entry *)src->m_kern_entries;
        uint8_t row_index = glyph_rows[first - src->m_gylphs];
        if(row_index == PTE_NO_COMPACT_KERN_ROW || second_index > UINT8_MAX) return 0;

        uint32_t low = row_offsets[row_index];
        uint32_t high = row_offsets[(uint16_t)row_index + 1U];
        while(low < high) {
            uint32_t mid = low + (high - low) / 2;
            pte_compact_kern_entry entry = entries[mid];
            uint8_t entry_second = (uint8_t)entry;
            if(entry_second == (uint8_t)second_index) return compact_kern_amount(entry);
            if(entry_second < (uint8_t)second_index) low = mid + 1;
            else high = mid;
        }
        return 0;
    }
    else {
        const uint16_t * glyph_rows = (const uint16_t *)src->m_glyph_kern_rows;
        const pte_kern_row * rows = (const pte_kern_row *)src->m_kern_rows;
        const pte_kern_entry * entries = (const pte_kern_entry *)src->m_kern_entries;
        uint16_t row_index = glyph_rows[first - src->m_gylphs];
        if(row_index == PTE_NO_KERN_ROW) return 0;

        const pte_kern_row * row = &rows[row_index];
        uint32_t low = row->offset;
        uint32_t high = row->offset + row->count;
        while(low < high) {
            uint32_t mid = low + (high - low) / 2;
            const pte_kern_entry * entry = &entries[mid];
            if(entry->second_glyph == second_index) return entry->amount;
            if(entry->second_glyph < second_index) low = mid + 1;
            else high = mid;
        }
        return 0;
    }
}

static void blend_pixel(pte_render_ctx_t * ctx, int32_t x, int32_t y, int32_t alpha)
{
    if(alpha <= 0 || x < 0 || y < 0 || x >= ctx->width || y >= ctx->height) return;

    if(ctx->measure) {
        ctx->min_x = LV_MIN(ctx->min_x, x);
        ctx->min_y = LV_MIN(ctx->min_y, y);
        ctx->max_x = LV_MAX(ctx->max_x, x);
        ctx->max_y = LV_MAX(ctx->max_y, y);
        return;
    }

    uint8_t * pixel = ctx->bitmap + y * ctx->stride + x;
    *pixel = LV_MIN(alpha, 255);
}

#include "pte_resample.h"

typedef struct {
    int first, last;
} pte_ink_span;

/* Only the outermost black runs matter for bounds. Keep the previous
 * literal span across Y groups because a group can start with a repeat. */
static void measure_rows(pte_bitmap_decoder * decoder, int width, int lines, int y,
                         pte_ink_span * previous, pte_render_ctx_t * ctx)
{
    pte_rice_state * state = &decoder->rice;
    for(int i = 0; i < lines; ++i, ++decoder->row) {
        if(!pteRepeatedRow(decoder, decoder->row)) {
            previous->first = width;
            previous->last = -1;
            for(int x = 0; x < width;) {
                pteEnsureRun(state);
                int take = LV_MIN(state->pixels_to_go, width - x);
                if(state->col) {
                    if(previous->last < 0) previous->first = x;
                    previous->last = x + take - 1;
                }
                x += take;
                state->pixels_to_go -= take;
            }
        }
        if(previous->last < 0 || y < 0 || y >= ctx->height) continue;
        ctx->min_x = LV_MIN(ctx->min_x, previous->first);
        ctx->max_x = LV_MAX(ctx->max_x, previous->last);
        ctx->min_y = LV_MIN(ctx->min_y, y);
        ctx->max_y = y;
    }
}

static void blt_horz_cmprs_resize(pte_bitmap_decoder * decoder, pte_resample_buffer * buffer,
                                  int32_t src_width, int32_t dst_x, int32_t dst_y, int32_t ra, int32_t rb,
                                  int32_t sub_offset_x, int32_t lines, int32_t overspill, pte_render_ctx_t * ctx)
{
    if(!decoder->buckets && !pteResamplePrepare(decoder, buffer, src_width, ra, rb, sub_offset_x)) return;
    pteResampleRows(decoder, lines);
    for(int p = 0; p < decoder->count; ++p) {
        const pte_resample_bucket * bucket = &decoder->buckets[p];
        int32_t div = bucket->span * (lines + overspill);
        if(bucket->total > 0 && div > 0) blend_pixel(ctx, dst_x, dst_y, (bucket->total << 8) / div);
        dst_x++;
    }
}

static void draw_glyph(const pte_font_dsc_t * dsc, const pte_glyph * glyph, int32_t x, int32_t y,
                       pte_render_ctx_t * ctx)
{
    const int32_t ra = dsc->size;
    const int32_t rb = dsc->src->m_size;
    int32_t acc = rb;
    pte_bitmap_decoder decoder;
    pte_resample_buffer buffer = {NULL, 0};
    int32_t cy = 0;
    int32_t last_cy = 0;
    bool finished = false;
    bitmapDecoderInit(&decoder, dsc->src, glyph);

    x = (x * rb) / ra;
    y = (y * rb) / ra;
    int32_t val_x = (x + glyph->xoffset) * ra;
    int32_t offset_x = val_x / rb;
    int32_t sub_offset_x = val_x % rb;
    if (sub_offset_x < 0) {
        offset_x--;
        sub_offset_x += rb;
    }
    int32_t val_y = (y - glyph->yoffset) * ra;
    int32_t offset_y = val_y / rb;
    int32_t mod_y = val_y % rb;
    if (mod_y < 0) {
        offset_y--;
        mod_y += rb;
    }
    int32_t sub_offset_y = rb - mod_y - 1;
    if(sub_offset_y) --offset_y;

    /* A single ink sample survives integer alpha rounding when the bucket
     * area is <= 256. Otherwise, or if X clipping can hide an entire run,
     * use the full coverage calculation. Y grouping stays identical. */
    const int step = LV_MIN(ra, rb);
    int padding = 0;
    bool bounds_only = ctx->measure && (rb - 1) / ra < 16 && offset_x >= 0;
    pte_ink_span previous = {0, -1};
    if(bounds_only) {
        padding = pteSourcePadding(ra, rb, sub_offset_x);
        bounds_only = ((int64_t)glyph->width + padding - 1) * step / rb + offset_x < ctx->width;
        if(bounds_only) ctx->min_x = glyph->width;
    }

    while(!finished) {
        acc -= ra;
        if(acc <= 0) {
            int32_t lines = cy - last_cy;
            int32_t overspill = 0;
            if(sub_offset_y > 0) {
                overspill = cy - (sub_offset_y * cy) / rb;
                lines -= overspill;
                cy -= overspill;
                sub_offset_y = 0;
            }
            else if(cy >= glyph->height) {
                overspill = cy - glyph->height;
                lines -= overspill;
                finished = true;
            }

            if(bounds_only && lines > 0) {
                measure_rows(&decoder, glyph->width, LV_MIN(lines, glyph->height - decoder.row),
                             offset_y, &previous, ctx);
            }
            else if(lines > 0) {
                blt_horz_cmprs_resize(&decoder, &buffer, glyph->width, offset_x, offset_y,
                                      ra, rb, sub_offset_x, lines,
                                      overspill, ctx);
            }
            offset_y++;
            last_cy = cy;
            acc += rb;
        }
        ++cy;
    }
    if(bounds_only && ctx->max_x >= 0) {
        /* Invert the resampler's ceil-spaced bucket boundaries once. */
        ctx->min_x = offset_x + ((int64_t)ctx->min_x + padding) * step / rb;
        ctx->max_x = offset_x + ((int64_t)ctx->max_x + padding) * step / rb;
    }
    lv_free(buffer.buckets);
}

static void measure_glyph(pte_font_dsc_t * dsc, const pte_glyph * glyph)
{
    if(dsc->last_metrics_code == glyph->code) return;

    const int32_t baseline = (dsc->src->m_baseline * dsc->size) / dsc->src->m_size;
    const int32_t line_height = (dsc->src->m_line_height * dsc->size) / dsc->src->m_size;
    const int32_t neg_x_offset = glyph->xoffset < 0 ? -glyph->xoffset : 0;
    const int32_t origin_x = scale_box(dsc, neg_x_offset + 2) + 4;
    const int32_t origin_y = baseline + 4;
    pte_render_ctx_t ctx = {
        .width = LV_MAX(origin_x + scale_box(dsc, glyph->xadvance + glyph->width + 4) + 4, 8),
        .height = LV_MAX(line_height * 2 + 8, 8),
        .measure = true,
    };
    ctx.min_x = ctx.width;
    ctx.min_y = ctx.height;
    ctx.max_x = -1;
    ctx.max_y = -1;
    draw_glyph(dsc, glyph, origin_x, origin_y, &ctx);

    dsc->last_metrics_code = glyph->code;
    if(ctx.max_x < ctx.min_x || ctx.max_y < ctx.min_y) {
        dsc->last_metrics_ofs_x = 0;
        dsc->last_metrics_ofs_y = 0;
        dsc->last_metrics_box_w = 0;
        dsc->last_metrics_box_h = 0;
        return;
    }

    dsc->last_metrics_ofs_x = ctx.min_x - origin_x;
    dsc->last_metrics_ofs_y = ctx.min_y - origin_y - 1;
    dsc->last_metrics_box_w = ctx.max_x - ctx.min_x + 1;
    dsc->last_metrics_box_h = ctx.max_y - ctx.min_y + 2;
}

static bool pte_get_glyph_dsc_cb(const lv_font_t * font, lv_font_glyph_dsc_t * out, uint32_t letter,
                                 uint32_t next)
{
    pte_font_dsc_t * dsc = (pte_font_dsc_t *)font->dsc;
    const pte_glyph * glyph = find_glyph(dsc->src, letter);
    if(glyph == NULL) return false;

    measure_glyph(dsc, glyph);
    int32_t advance = scale_value(dsc, glyph->xadvance);
    int32_t kern = font->kerning == LV_FONT_KERNING_NORMAL ?
                   find_kern(dsc->src, glyph, next) : 0;
    advance += scale_value(dsc, kern);

    out->adv_w = (uint16_t)LV_MAX(advance, 0);
    out->ofs_x = dsc->last_metrics_ofs_x;
    out->ofs_y = -dsc->last_metrics_ofs_y - dsc->last_metrics_box_h;
    out->box_w = dsc->last_metrics_box_w;
    out->box_h = dsc->last_metrics_box_h;
    out->is_placeholder = 0;
    out->format = LV_FONT_GLYPH_FORMAT_A8;
    out->gid.index = letter;
    return true;
}

static const void * pte_get_glyph_bitmap_cb(lv_font_glyph_dsc_t * glyph_dsc, lv_draw_buf_t * draw_buf)
{
    pte_font_dsc_t * dsc = (pte_font_dsc_t *)glyph_dsc->resolved_font->dsc;
    const pte_glyph * glyph = find_glyph(dsc->src, glyph_dsc->gid.index);
    if(glyph == NULL || draw_buf == NULL) return NULL;

    lv_memzero(draw_buf->data, draw_buf->header.stride * glyph_dsc->box_h);
    pte_render_ctx_t ctx = {
        .bitmap = draw_buf->data,
        .stride = draw_buf->header.stride,
        .width = glyph_dsc->box_w,
        .height = glyph_dsc->box_h,
    };
    draw_glyph(dsc, glyph, -glyph_dsc->ofs_x, glyph_dsc->ofs_y + glyph_dsc->box_h, &ctx);
    return draw_buf;
}
