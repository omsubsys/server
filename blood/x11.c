#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <xcb/xcb.h>

#define MAX_WINDOWS 4096
#define TITLE_BYTES 512

struct window {
    xcb_window_t id;
    uint16_t width;
    uint16_t height;
    unsigned destroyed;
    size_t title_len;
    uint8_t title[TITLE_BYTES];
};

struct desktop {
    xcb_connection_t *connection;
    xcb_window_t root;
    xcb_atom_t clients;
    xcb_atom_t title;
    xcb_atom_t utf8;
    size_t count;
    struct window windows[MAX_WINDOWS];
};

static xcb_atom_t atom(xcb_connection_t *connection, const char *name) {
    xcb_intern_atom_reply_t *reply = xcb_intern_atom_reply(
        connection, xcb_intern_atom(connection, 0, strlen(name), name), NULL);
    if (!reply) {
        return XCB_ATOM_NONE;
    }
    xcb_atom_t value = reply->atom;
    free(reply);
    return value;
}

void guest_x11_close(struct desktop *desktop) {
    xcb_disconnect(desktop->connection);
    free(desktop);
}

struct desktop *guest_x11_open(const char *display) {
    int screen_number;
    xcb_connection_t *connection = xcb_connect(display, &screen_number);
    if (xcb_connection_has_error(connection)) {
        xcb_disconnect(connection);
        return NULL;
    }
    xcb_screen_iterator_t screen = xcb_setup_roots_iterator(xcb_get_setup(connection));
    for (int index = 0; index < screen_number && screen.rem; ++index) {
        xcb_screen_next(&screen);
    }
    struct desktop *desktop = screen.rem ? calloc(1, sizeof(*desktop)) : NULL;
    if (!desktop) {
        xcb_disconnect(connection);
        return NULL;
    }
    desktop->connection = connection;
    desktop->root = screen.data->root;
    desktop->clients = atom(connection, "_NET_CLIENT_LIST");
    desktop->title = atom(connection, "_NET_WM_NAME");
    desktop->utf8 = atom(connection, "UTF8_STRING");
    if (!desktop->clients || !desktop->title || !desktop->utf8) {
        guest_x11_close(desktop);
        return NULL;
    }
    return desktop;
}

static xcb_get_property_reply_t *property(const struct desktop *desktop,
                                         xcb_window_t id, xcb_atom_t key,
                                         xcb_atom_t type, uint32_t max_words,
                                         xcb_generic_error_t **error) {
    xcb_connection_t *connection = desktop->connection;
    return xcb_get_property_reply(connection,
        xcb_get_property(connection, 0, id, key, type, 0, max_words), error);
}

static int vanished(xcb_generic_error_t *error) {
    int result = error && (error->error_code == XCB_WINDOW || error->error_code == XCB_DRAWABLE);
    free(error);
    return result ? 0 : -1;
}

static int read_window(struct desktop *desktop, xcb_window_t id, struct window *window) {
    xcb_connection_t *connection = desktop->connection;
    xcb_generic_error_t *error = NULL;
    xcb_get_window_attributes_reply_t *attributes = xcb_get_window_attributes_reply(
        connection, xcb_get_window_attributes(connection, id), &error);
    if (!attributes) {
        return vanished(error);
    }
    int visible = attributes->_class == XCB_WINDOW_CLASS_INPUT_OUTPUT &&
        attributes->map_state == XCB_MAP_STATE_VIEWABLE && !attributes->override_redirect;
    free(attributes);
    uint32_t mask = visible ? XCB_EVENT_MASK_STRUCTURE_NOTIFY : XCB_EVENT_MASK_NO_EVENT;
    error = xcb_request_check(connection, xcb_change_window_attributes_checked(
        connection, id, XCB_CW_EVENT_MASK, &mask));
    if (error) {
        return vanished(error);
    }
    if (!visible) {
        return 0;
    }

    xcb_get_geometry_reply_t *geometry = xcb_get_geometry_reply(
        connection, xcb_get_geometry(connection, id), &error);
    if (!geometry) {
        return vanished(error);
    }
    window->id = id;
    window->width = geometry->width;
    window->height = geometry->height;
    window->destroyed = 0;
    free(geometry);

    xcb_get_property_reply_t *title = property(desktop, id, desktop->title,
                                              desktop->utf8, TITLE_BYTES / 4, &error);
    if (title && title->type == XCB_ATOM_NONE) {
        free(title);
        title = property(desktop, id, XCB_ATOM_WM_NAME, XCB_ATOM_STRING, TITLE_BYTES / 4, &error);
    }
    if (!title) {
        return vanished(error);
    }
    int title_length = xcb_get_property_value_length(title);
    if (title_length < 0 || title_length > TITLE_BYTES) {
        free(title);
        return -1;
    }
    window->title_len = title_length;
    memcpy(window->title, xcb_get_property_value(title), window->title_len);
    free(title);
    return 1;
}

static int compare_ids(const void *left, const void *right) {
    xcb_window_t first = *(const xcb_window_t *)left;
    xcb_window_t second = *(const xcb_window_t *)right;
    return (first > second) - (first < second);
}

int32_t guest_x11_refresh(struct desktop *desktop) {
    xcb_connection_t *connection = desktop->connection;
    xcb_get_property_reply_t *clients = property(desktop, desktop->root, desktop->clients,
                                               XCB_ATOM_WINDOW, MAX_WINDOWS, NULL);
    if (!clients || clients->bytes_after) {
        free(clients);
        return -1;
    }
    xcb_query_tree_reply_t *tree = NULL;
    xcb_window_t *ids = xcb_get_property_value(clients);
    int count = xcb_get_property_value_length(clients) / sizeof(*ids);
    if (clients->format != 32) {
        tree = xcb_query_tree_reply(connection, xcb_query_tree(connection, desktop->root), NULL);
        if (!tree) {
            free(clients);
            return -1;
        }
        ids = xcb_query_tree_children(tree);
        count = xcb_query_tree_children_length(tree);
    }

    int result = -1;
    if (count <= MAX_WINDOWS) {
        qsort(ids, count, sizeof(*ids), compare_ids);
        desktop->count = 0;
        result = 0;
        for (int index = 0; index < count; ++index) {
            if (ids[index] == desktop->root || (index > 0 && ids[index] == ids[index - 1])) {
                continue;
            }
            result = read_window(desktop, ids[index], &desktop->windows[desktop->count]);
            if (result < 0) {
                break;
            }
            desktop->count += result;
        }
    }
    free(tree);
    free(clients);
    if (result < 0 || xcb_connection_has_error(connection)) {
        return -1;
    }

    xcb_generic_event_t *event;
    while ((event = xcb_poll_for_event(connection))) {
        if ((event->response_type & 127) == XCB_DESTROY_NOTIFY) {
            xcb_window_t id = ((xcb_destroy_notify_event_t *)event)->window;
            // Each record starts with its window ID, and inventory is sorted by ID.
            struct window *window = bsearch(&id, desktop->windows, desktop->count,
                                           sizeof(*window), compare_ids);
            if (window) {
                window->destroyed = 1;
            }
        }
        free(event);
    }
    return xcb_connection_has_error(connection) ? -1 : (int32_t)desktop->count;
}

int32_t guest_x11_window(const struct desktop *desktop, uint32_t index,
                        uint32_t *fields, size_t field_count, uint8_t *title, size_t title_size) {
    if (index >= desktop->count || field_count != 4) {
        return -1;
    }
    const struct window *window = &desktop->windows[index];
    if (window->title_len > title_size) {
        return -1;
    }
    fields[0] = window->id;
    fields[1] = window->width;
    fields[2] = window->height;
    fields[3] = window->destroyed;
    memcpy(title, window->title, window->title_len);
    return (int32_t)window->title_len;
}
