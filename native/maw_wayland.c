#define _GNU_SOURCE
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>
#include "wlr-screencopy-unstable-v1-client.h"
#include "virtual-keyboard-unstable-v1-client.h"
#include "wlr-virtual-pointer-unstable-v1-client.h"

#define MAX_OUTPUTS 32
struct output {
    struct wl_output *proxy;
    uint32_t global;
    int width, height, scale, transform;
    char name[128];
};
struct context {
    struct wl_display *display;
    struct wl_registry *registry;
    struct wl_shm *shm;
    struct wl_seat *seat;
    struct zwlr_screencopy_manager_v1 *capture;
    struct zwp_virtual_keyboard_manager_v1 *keyboard_manager;
    struct zwp_virtual_keyboard_v1 *keyboard;
    struct zwlr_virtual_pointer_manager_v1 *pointer_manager;
    struct zwlr_virtual_pointer_v1 *pointer;
    bool mouse_held;
    struct output outputs[MAX_OUTPUTS];
    int count;
    struct wl_buffer *buffer;
    void *pixels;
    size_t bytes;
    uint32_t width, height, stride, format, flags;
    bool complete, failed;
    bool held[256];
    char error[256];
};
struct frame_info {
    void *pixels;
    uint32_t width, height, stride, format, flags;
};
static _Thread_local char open_error[256];
static int fail(struct context *ctx, const char *message) {
    snprintf(ctx->error, sizeof(ctx->error), "%s", message);
    return -1;
}
static int64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}
/* Every socket wait is bounded, including a locked or disconnected desktop. */
static int dispatch(struct context *ctx, int64_t deadline) {
    while (wl_display_prepare_read(ctx->display) != 0) {
        int pending = wl_display_dispatch_pending(ctx->display);
        if (pending < 0)
            return fail(ctx, "Wayland connection was lost");
        if (pending > 0) return 0;
    }
    if (wl_display_flush(ctx->display) < 0 && errno != EAGAIN) {
        wl_display_cancel_read(ctx->display);
        return fail(ctx, "Cannot flush the Wayland connection");
    }
    int64_t remaining = deadline - now_ms();
    if (remaining <= 0) {
        wl_display_cancel_read(ctx->display);
        return fail(ctx, "Wayland did not respond within 5 seconds");
    }
    struct pollfd fd = {.fd = wl_display_get_fd(ctx->display), .events = POLLIN};
    int result = poll(&fd, 1, (int)remaining);
    if (result <= 0) {
        wl_display_cancel_read(ctx->display);
        return fail(ctx, result == 0 ? "Wayland did not respond within 5 seconds" : "Wayland poll failed");
    }
    if (wl_display_read_events(ctx->display) < 0 || wl_display_dispatch_pending(ctx->display) < 0)
        return fail(ctx, "Wayland connection was lost");
    return 0;
}
static void sync_done(void *data, struct wl_callback *callback, uint32_t serial) {
    *(bool *)data = true;
    wl_callback_destroy(callback);
}
static const struct wl_callback_listener sync_listener = {.done = sync_done};
static int sync_display(struct context *ctx) {
    bool done = false;
    struct wl_callback *callback = wl_display_sync(ctx->display);
    wl_callback_add_listener(callback, &sync_listener, &done);
    int64_t deadline = now_ms() + 5000;
    while (!done) {
        if (dispatch(ctx, deadline) < 0) {
            wl_callback_destroy(callback);
            return -1;
        }
    }
    return 0;
}
static void output_geometry(void *data, struct wl_output *proxy, int32_t x, int32_t y,
        int32_t pw, int32_t ph, int32_t subpixel, const char *make, const char *model, int32_t transform) {
    ((struct output *)data)->transform = transform;
}
static void output_mode(void *data, struct wl_output *proxy, uint32_t flags,
        int32_t width, int32_t height, int32_t refresh) {
    if (flags & WL_OUTPUT_MODE_CURRENT) {
        ((struct output *)data)->width = width;
        ((struct output *)data)->height = height;
    }
}
static void output_scale(void *data, struct wl_output *proxy, int32_t scale) {
    ((struct output *)data)->scale = scale;
}
static void output_done(void *data, struct wl_output *proxy) {}
static void output_name(void *data, struct wl_output *proxy, const char *name) {
    snprintf(((struct output *)data)->name, 128, "%s", name);
}
static void output_description(void *data, struct wl_output *proxy, const char *description) {}
static const struct wl_output_listener output_listener = {
    .geometry = output_geometry, .mode = output_mode, .done = output_done,
    .scale = output_scale, .name = output_name, .description = output_description,
};
static void shm_format(void *data, struct wl_shm *shm, uint32_t format) {}
static const struct wl_shm_listener shm_listener = {.format = shm_format};
static void seat_capabilities(void *data, struct wl_seat *seat, uint32_t capabilities) {}
static void seat_name(void *data, struct wl_seat *seat, const char *name) {}
static const struct wl_seat_listener seat_listener = {.capabilities = seat_capabilities, .name = seat_name};
static void global(void *data, struct wl_registry *registry, uint32_t name,
        const char *interface, uint32_t version) {
    struct context *ctx = data;
    if (!strcmp(interface, "wl_output") && ctx->count < MAX_OUTPUTS) {
        struct output *out = &ctx->outputs[ctx->count++];
        out->proxy = wl_registry_bind(registry, name, &wl_output_interface, version < 4 ? version : 4);
        out->global = name;
        out->scale = 1;
        snprintf(out->name, sizeof(out->name), "Output-%d", ctx->count);
        wl_output_add_listener(out->proxy, &output_listener, out);
    } else if (!strcmp(interface, "wl_shm")) {
        ctx->shm = wl_registry_bind(registry, name, &wl_shm_interface, 1);
        wl_shm_add_listener(ctx->shm, &shm_listener, ctx);
    } else if (!strcmp(interface, "wl_seat") && !ctx->seat) {
        ctx->seat = wl_registry_bind(registry, name, &wl_seat_interface, 1);
        wl_seat_add_listener(ctx->seat, &seat_listener, ctx);
    } else if (!strcmp(interface, "zwlr_screencopy_manager_v1")) {
        ctx->capture = wl_registry_bind(registry, name, &zwlr_screencopy_manager_v1_interface, 1);
    } else if (!strcmp(interface, "zwp_virtual_keyboard_manager_v1")) {
        ctx->keyboard_manager = wl_registry_bind(registry, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
    } else if (!strcmp(interface, "zwlr_virtual_pointer_manager_v1")) {
        ctx->pointer_manager = wl_registry_bind(registry, name, &zwlr_virtual_pointer_manager_v1_interface, 1);
    }
}
static void global_remove(void *data, struct wl_registry *registry, uint32_t name) {
    struct context *ctx = data;
    for (int i = 0; i < ctx->count; ++i)
        if (ctx->outputs[i].global == name) ctx->outputs[i].width = 0;
}
static const struct wl_registry_listener registry_listener = {.global = global, .global_remove = global_remove};
static void free_buffer(struct context *ctx) {
    if (ctx->buffer) wl_buffer_destroy(ctx->buffer);
    if (ctx->pixels) munmap(ctx->pixels, ctx->bytes);
    ctx->buffer = NULL;
    ctx->pixels = NULL;
}
static void buffer_release(void *data, struct wl_buffer *buffer) {}
static const struct wl_buffer_listener buffer_listener = {.release = buffer_release};
static void frame_buffer(void *data, struct zwlr_screencopy_frame_v1 *frame,
        uint32_t format, uint32_t width, uint32_t height, uint32_t stride) {
    struct context *ctx = data;
    if (!width || !height || width > 16384 || height > 16384 || stride < (uint64_t)width * 4 ||
            (uint64_t)stride * height > 512UL * 1024 * 1024) {
        fail(ctx, "Invalid Wayland capture buffer dimensions");
        ctx->failed = true;
        return;
    }
    if (!ctx->buffer || ctx->width != width || ctx->height != height ||
            ctx->stride != stride || ctx->format != format) {
        free_buffer(ctx);
        ctx->width = width; ctx->height = height; ctx->stride = stride; ctx->format = format;
        ctx->bytes = (size_t)stride * height;
        int fd = memfd_create("maw-capture", MFD_CLOEXEC);
        if (fd < 0 || ftruncate(fd, (off_t)ctx->bytes) < 0) {
            if (fd >= 0) close(fd);
            fail(ctx, "Could not allocate the screen capture buffer");
            ctx->failed = true;
            return;
        }
        ctx->pixels = mmap(NULL, ctx->bytes, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        if (ctx->pixels == MAP_FAILED) {
            ctx->pixels = NULL;
            close(fd);
            fail(ctx, "Could not map the screen capture buffer");
            ctx->failed = true;
            return;
        }
        struct wl_shm_pool *pool = wl_shm_create_pool(ctx->shm, fd, (int)ctx->bytes);
        ctx->buffer = wl_shm_pool_create_buffer(pool, 0, width, height, stride, format);
        wl_buffer_add_listener(ctx->buffer, &buffer_listener, ctx);
        wl_shm_pool_destroy(pool);
        close(fd);
    }
    zwlr_screencopy_frame_v1_copy(frame, ctx->buffer);
}
static void frame_flags(void *data, struct zwlr_screencopy_frame_v1 *frame, uint32_t flags) {
    ((struct context *)data)->flags = flags;
}
static void frame_ready(void *data, struct zwlr_screencopy_frame_v1 *frame,
        uint32_t hi, uint32_t lo, uint32_t ns) { ((struct context *)data)->complete = true; }
static void frame_failed(void *data, struct zwlr_screencopy_frame_v1 *frame) {
    struct context *ctx = data;
    ctx->failed = true;
    fail(ctx, "The compositor refused screen capture (screen locked or output unavailable)");
}
static const struct zwlr_screencopy_frame_v1_listener frame_listener = {
    .buffer = frame_buffer, .flags = frame_flags, .ready = frame_ready, .failed = frame_failed,
};
static int init_keyboard(struct context *ctx) {
    if (ctx->keyboard) return 0;
    if (!ctx->keyboard_manager || !ctx->seat)
        return fail(ctx, "The compositor does not expose the virtual-keyboard protocol");
    struct xkb_context *xkb = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    if (!xkb) return fail(ctx, "Could not create the keyboard map context");
    struct xkb_rule_names names = {.layout = "us"};
    struct xkb_keymap *map = xkb_keymap_new_from_names(xkb, &names, XKB_KEYMAP_COMPILE_NO_FLAGS);
    char *text = map ? xkb_keymap_get_as_string(map, XKB_KEYMAP_FORMAT_TEXT_V1) : NULL;
    if (!text) {
        if (map) xkb_keymap_unref(map);
        xkb_context_unref(xkb);
        return fail(ctx, "Could not create a US keyboard map");
    }
    size_t length = strlen(text) + 1;
    int fd = memfd_create("maw-keymap", MFD_CLOEXEC);
    int result = -1;
    if (fd >= 0 && ftruncate(fd, (off_t)length) == 0) {
        void *memory = mmap(NULL, length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        if (memory != MAP_FAILED) {
            memcpy(memory, text, length);
            munmap(memory, length);
            ctx->keyboard = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(ctx->keyboard_manager, ctx->seat);
            zwp_virtual_keyboard_v1_keymap(ctx->keyboard, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, fd, length);
            zwp_virtual_keyboard_v1_modifiers(ctx->keyboard, 0, 0, 0, 0);
            result = sync_display(ctx);
        }
    }
    if (fd >= 0) close(fd);
    free(text);
    xkb_keymap_unref(map);
    xkb_context_unref(xkb);
    if (result < 0 && !ctx->error[0]) fail(ctx, "Could not upload the keyboard map");
    return result;
}
void maw_close(struct context *ctx) {
    if (!ctx) return;
    if (ctx->pointer) {
        if (ctx->mouse_held) {
            zwlr_virtual_pointer_v1_button(ctx->pointer, (uint32_t)now_ms(), 0x110, 0);
            zwlr_virtual_pointer_v1_frame(ctx->pointer);
        }
        zwlr_virtual_pointer_v1_destroy(ctx->pointer);
        wl_display_flush(ctx->display);
    }
    if (ctx->keyboard) {
        for (int code = 0; code < 256; ++code)
            if (ctx->held[code]) zwp_virtual_keyboard_v1_key(ctx->keyboard, (uint32_t)now_ms(), code, 0);
        zwp_virtual_keyboard_v1_modifiers(ctx->keyboard, 0, 0, 0, 0);
        zwp_virtual_keyboard_v1_destroy(ctx->keyboard);
        wl_display_flush(ctx->display);
    }
    free_buffer(ctx);
    if (ctx->capture) zwlr_screencopy_manager_v1_destroy(ctx->capture);
    if (ctx->keyboard_manager) zwp_virtual_keyboard_manager_v1_destroy(ctx->keyboard_manager);
    if (ctx->pointer_manager) zwlr_virtual_pointer_manager_v1_destroy(ctx->pointer_manager);
    if (ctx->seat) wl_seat_destroy(ctx->seat);
    if (ctx->shm) wl_shm_destroy(ctx->shm);
    for (int i = 0; i < ctx->count; ++i) wl_output_destroy(ctx->outputs[i].proxy);
    if (ctx->registry) wl_registry_destroy(ctx->registry);
    if (ctx->display) wl_display_disconnect(ctx->display);
    free(ctx);
}
struct context *maw_open(int need_capture) {
    struct context *ctx = calloc(1, sizeof(*ctx));
    if (!ctx) { snprintf(open_error, sizeof(open_error), "Out of memory"); return NULL; }
    ctx->display = wl_display_connect(NULL);
    if (!ctx->display) {
        snprintf(open_error, sizeof(open_error), "Cannot connect to WAYLAND_DISPLAY: %s", strerror(errno));
        free(ctx);
        return NULL;
    }
    ctx->registry = wl_display_get_registry(ctx->display);
    wl_registry_add_listener(ctx->registry, &registry_listener, ctx);
    if (sync_display(ctx) < 0 || sync_display(ctx) < 0) goto error;
    if (need_capture && (!ctx->capture || !ctx->shm || !ctx->count)) {
        fail(ctx, "The compositor does not expose wlr-screencopy screen capture");
        goto error;
    }
    return ctx;
error:
    snprintf(open_error, sizeof(open_error), "%s", ctx->error);
    maw_close(ctx);
    return NULL;
}
const char *maw_error(struct context *ctx) { return ctx ? ctx->error : open_error; }
int maw_output_count(struct context *ctx) { return ctx->count; }
int maw_keyboard_available(struct context *ctx) { return ctx->keyboard_manager && ctx->seat; }
int maw_mouse_available(struct context *ctx) { return ctx->pointer_manager != NULL; }
const char *maw_output_name(struct context *ctx, int i) {
    return i >= 0 && i < ctx->count ? ctx->outputs[i].name : "";
}
int maw_output_dimension(struct context *ctx, int i, int axis) {
    if (i < 0 || i >= ctx->count) return 0;
    struct output *out = &ctx->outputs[i];
    bool swap = out->transform % 2;
    return (axis == 0) != swap ? out->width : out->height;
}
int maw_capture(struct context *ctx, int output, struct frame_info *info) {
    if (!ctx->capture || output < 0 || output >= ctx->count || !ctx->outputs[output].width)
        return fail(ctx, "The requested Wayland output is not available");
    ctx->complete = false; ctx->failed = false; ctx->flags = 0; ctx->error[0] = 0;
    struct zwlr_screencopy_frame_v1 *frame = zwlr_screencopy_manager_v1_capture_output(
        ctx->capture, 0, ctx->outputs[output].proxy);
    zwlr_screencopy_frame_v1_add_listener(frame, &frame_listener, ctx);
    int64_t deadline = now_ms() + 5000;
    while (!ctx->complete && !ctx->failed) {
        if (dispatch(ctx, deadline) < 0) { ctx->failed = true; break; }
    }
    zwlr_screencopy_frame_v1_destroy(frame);
    if (ctx->failed) { free_buffer(ctx); return -1; }
    *info = (struct frame_info){ctx->pixels, ctx->width, ctx->height, ctx->stride, ctx->format, ctx->flags};
    return 0;
}
int maw_key(struct context *ctx, uint32_t code, int down) {
    if (code >= 256) return fail(ctx, "Invalid keyboard scan code");
    if (init_keyboard(ctx) < 0) return -1;
    if (ctx->held[code] == (bool)down) return 0;
    zwp_virtual_keyboard_v1_key(ctx->keyboard, (uint32_t)now_ms(), code, !!down);
    ctx->held[code] = !!down;
    if (code == 29 || code == 97) { /* KEY_LEFTCTRL / KEY_RIGHTCTRL */
        uint32_t mods = (ctx->held[29] || ctx->held[97]) ? 0x04 : 0;
        zwp_virtual_keyboard_v1_modifiers(ctx->keyboard, mods, 0, 0, 0);
    }
    return sync_display(ctx);
}
int maw_button(struct context *ctx, int down) {
    if (!ctx->pointer_manager)
        return fail(ctx, "The compositor does not expose virtual-pointer mouse input");
    if (!ctx->pointer)
        ctx->pointer = zwlr_virtual_pointer_manager_v1_create_virtual_pointer(ctx->pointer_manager, ctx->seat);
    if (ctx->mouse_held == (bool)down) return 0;
    zwlr_virtual_pointer_v1_button(ctx->pointer, (uint32_t)now_ms(), 0x110, !!down); /* BTN_LEFT */
    zwlr_virtual_pointer_v1_frame(ctx->pointer);
    ctx->mouse_held = !!down;
    return sync_display(ctx);
}
int maw_move_absolute(struct context *ctx, uint32_t x, uint32_t y, uint32_t width, uint32_t height) {
    if (!ctx->pointer_manager)
        return fail(ctx, "The compositor does not expose virtual-pointer mouse input");
    if (!width || !height || x >= width || y >= height)
        return fail(ctx, "Pointer position lies outside the layout");
    if (!ctx->pointer)
        ctx->pointer = zwlr_virtual_pointer_manager_v1_create_virtual_pointer(ctx->pointer_manager, ctx->seat);
    zwlr_virtual_pointer_v1_motion_absolute(ctx->pointer, (uint32_t)now_ms(), x, y, width, height);
    zwlr_virtual_pointer_v1_frame(ctx->pointer);
    return sync_display(ctx);
}
