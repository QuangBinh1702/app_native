// Minimal Rockchip RGA IM2D helper for Python ctypes.
//
// Build on RK3588S:
//   g++ -O3 -fPIC -shared src/rga/rga_helper.cpp -o src/rga/librga_helper.so -lrga

#include <stdint.h>
#include <string.h>

#include "im2d.hpp"
#include "RgaUtils.h"

extern "C" int hr_rga_crop_resize_bgr888(
    uint8_t* src,
    int src_w,
    int src_h,
    int src_wstride,
    int crop_x,
    int crop_y,
    int crop_w,
    int crop_h,
    uint8_t* dst,
    int dst_w,
    int dst_h,
    int dst_wstride,
    int core_mask
) {
    if (src == nullptr || dst == nullptr) {
        return -100;
    }
    if (src_w <= 0 || src_h <= 0 || src_wstride < src_w) {
        return -101;
    }
    if (dst_w <= 0 || dst_h <= 0 || dst_wstride < dst_w) {
        return -102;
    }
    if (crop_x < 0 || crop_y < 0 || crop_w <= 0 || crop_h <= 0) {
        return -103;
    }
    if ((crop_x + crop_w) > src_w || (crop_y + crop_h) > src_h) {
        return -104;
    }

    rga_buffer_t src_img = wrapbuffer_virtualaddr(
        src,
        src_w,
        src_h,
        src_wstride,
        src_h,
        RK_FORMAT_BGR_888
    );
    rga_buffer_t dst_img = wrapbuffer_virtualaddr(
        dst,
        dst_w,
        dst_h,
        dst_wstride,
        dst_h,
        RK_FORMAT_BGR_888
    );
    rga_buffer_t pat_img;
    memset(&pat_img, 0, sizeof(pat_img));

    im_rect src_rect = {crop_x, crop_y, crop_w, crop_h};
    im_rect dst_rect = {0, 0, dst_w, dst_h};
    im_rect pat_rect = {0, 0, 0, 0};

    im_opt_t opt;
    memset(&opt, 0, sizeof(opt));
    opt.core = core_mask;

    int usage = IM_CROP | IM_SYNC;
    return improcess(
        src_img,
        dst_img,
        pat_img,
        src_rect,
        dst_rect,
        pat_rect,
        -1,
        nullptr,
        core_mask > 0 ? &opt : nullptr,
        usage
    );
}
