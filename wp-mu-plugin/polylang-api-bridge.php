<?php
/**
 * Plugin Name: Polylang API Bridge
 * Description: REST endpoints for Polylang + shared slug support + EN static page routing.
 */

// ─── Allow same slug for posts/pages in different Polylang languages ─────────
add_filter('wp_unique_post_slug', function ($slug, $post_id, $status, $type, $parent, $original) {
    if (!function_exists('pll_get_post_language')) {
        return $slug;
    }
    if (!in_array($type, ['page', 'post'])) {
        return $slug;
    }
    $lang = pll_get_post_language($post_id);
    if (!$lang) {
        return $slug;
    }
    if ($slug !== $original && preg_match('/^(.+)-\d+$/', $slug, $m)) {
        $desired = $m[1];
        global $wpdb;
        $conflicting_id = $wpdb->get_var($wpdb->prepare(
            "SELECT ID FROM $wpdb->posts WHERE post_name = %s AND post_type = %s AND ID != %d LIMIT 1",
            $desired, $type, $post_id
        ));
        if ($conflicting_id) {
            $conflicting_lang = pll_get_post_language((int) $conflicting_id);
            if ($conflicting_lang && $conflicting_lang !== $lang) {
                return $desired;
            }
        }
    }
    return $slug;
}, 10, 6);

// ─── EN /en/ Homepage: rewrite the redirect destination ──────────────────────
// Instead of blocking wp_redirect (which causes die()), we rewrite the
// destination to point back to /en/ so the redirect becomes a no-op,
// then on the next load parse_request sets up the correct query.
//
// Strategy: intercept at parse_request to set up the EN homepage query,
// and use pll_check_canonical_url + redirect_canonical to prevent redirects
// (these return false WITHOUT causing die()).

// Map EN URLs to PT page slugs (the theme templates are slug-based)
// When /en/xxx/ is accessed, we load the PT page (which has the full design)
// but set Polylang language to EN.
add_action('muplugins_loaded', function () {
    $uri = strtok(trim($_SERVER['REQUEST_URI'], '/'), '?');

    $en_to_pt = [
        'en'               => '/',              // Homepage
        'en/'              => '/',
        'en/about-us'      => '/sobre-nos/',     // About
        'en/about-us/'     => '/sobre-nos/',
        'en/contact'       => '/contato/',       // Contact
        'en/contact/'      => '/contato/',
        'en/privacy-policy'  => '/politicas-e-privacidade/',  // Privacy
        'en/privacy-policy/' => '/politicas-e-privacidade/',
    ];

    if (!isset($en_to_pt[$uri])) {
        return;
    }

    // Rewrite the URI to load the PT page (preserves theme template)
    $_SERVER['REQUEST_URI'] = $en_to_pt[$uri];
    $_SERVER['ACAS_LANG_OVERRIDE'] = 'en';

    // After WP loads, switch language to EN
    add_action('wp', function () {
        if (!isset($_SERVER['ACAS_LANG_OVERRIDE'])) return;
        if (!function_exists('PLL')) return;
        PLL()->curlang = PLL()->model->get_language('en');
    }, 0);
});

// ─── EN /en/blog/: block redirects and load EN posts ─────────────────────────
add_filter('pll_check_canonical_url', function ($url, $lang) {
    $uri = strtok(trim($_SERVER['REQUEST_URI'], '/'), '?');
    if (in_array($uri, ['en/blog', 'en/blog/'])) return false;
    return $url;
}, 1, 2);

add_filter('redirect_canonical', function ($url) {
    $uri = strtok(trim($_SERVER['REQUEST_URI'], '/'), '?');
    if (in_array($uri, ['en/blog', 'en/blog/'])) return false;
    return $url;
}, 1);

add_action('wp', function () {
    if (!function_exists('PLL')) return;

    $uri = strtok(trim($_SERVER['REQUEST_URI'], '/'), '?');
    if (!in_array($uri, ['en/blog', 'en/blog/'])) return;

    $_SERVER['ACAS_LANG_OVERRIDE'] = 'en';
    PLL()->curlang = PLL()->model->get_language('en');

    $en_lang = PLL()->model->get_language('en');
    $tax_query = [];
    if ($en_lang) {
        $tax_query = [[
            'taxonomy' => 'language',
            'field'    => 'term_taxonomy_id',
            'terms'    => $en_lang->term_taxonomy_id,
        ]];
    }

    global $wp_query;
    $wp_query = new WP_Query([
        'post_type'      => 'post',
        'post_status'    => 'publish',
        'posts_per_page' => (int) get_option('posts_per_page', 10),
        'tax_query'      => $tax_query,
    ]);
    $wp_query->is_home = true;
    $wp_query->is_singular = false;
    $wp_query->is_page = false;
    $wp_query->is_404 = false;
    status_header(200);
});

// ─── REST API endpoints ──────────────────────────────────────────────────────
add_action('rest_api_init', function () {

    register_rest_route('acas/v1', '/set-language', [
        'methods'  => 'POST',
        'callback' => function (WP_REST_Request $request) {
            if (!function_exists('pll_set_post_language'))
                return new WP_Error('no_polylang', 'Polylang is not active.', ['status' => 500]);
            $post_id = (int) $request->get_param('post_id');
            $lang    = sanitize_text_field($request->get_param('lang'));
            if (!$post_id || !$lang)
                return new WP_Error('missing_params', 'post_id and lang are required.', ['status' => 400]);
            if (!get_post($post_id))
                return new WP_Error('invalid_post', 'Post not found.', ['status' => 404]);
            pll_set_post_language($post_id, $lang);
            return ['success' => true, 'post_id' => $post_id, 'lang' => $lang];
        },
        'permission_callback' => function () { return current_user_can('edit_posts'); },
    ]);

    register_rest_route('acas/v1', '/link-translations', [
        'methods'  => 'POST',
        'callback' => function (WP_REST_Request $request) {
            if (!function_exists('pll_save_post_translations'))
                return new WP_Error('no_polylang', 'Polylang is not active.', ['status' => 500]);
            $pt_id = (int) $request->get_param('pt_id');
            $en_id = (int) $request->get_param('en_id');
            if (!$pt_id || !$en_id)
                return new WP_Error('missing_ids', 'Both pt_id and en_id are required.', ['status' => 400]);
            pll_set_post_language($pt_id, 'pt');
            pll_set_post_language($en_id, 'en');
            pll_save_post_translations(['pt' => $pt_id, 'en' => $en_id]);
            return ['success' => true, 'linked' => ['pt' => $pt_id, 'en' => $en_id]];
        },
        'permission_callback' => function () { return current_user_can('edit_posts'); },
    ]);

    register_rest_route('acas/v1', '/translations/(?P<id>\d+)', [
        'methods'  => 'GET',
        'callback' => function (WP_REST_Request $request) {
            if (!function_exists('pll_get_post_translations'))
                return new WP_Error('no_polylang', 'Polylang is not active.', ['status' => 500]);
            $post_id      = (int) $request['id'];
            $translations = pll_get_post_translations($post_id);
            $lang         = function_exists('pll_get_post_language') ? pll_get_post_language($post_id) : null;
            return ['post_id' => $post_id, 'language' => $lang, 'translations' => $translations];
        },
        'permission_callback' => function () { return current_user_can('read'); },
    ]);

    register_rest_route('acas/v1', '/fix-slug', [
        'methods'  => 'POST',
        'callback' => function (WP_REST_Request $request) {
            $post_id = (int) $request->get_param('post_id');
            $slug    = sanitize_title($request->get_param('slug'));
            if (!$post_id || !$slug)
                return new WP_Error('missing_params', 'post_id and slug are required.', ['status' => 400]);
            $result = wp_update_post(['ID' => $post_id, 'post_name' => $slug], true);
            if (is_wp_error($result)) return $result;
            $updated = get_post($post_id);
            flush_rewrite_rules();
            return ['success' => true, 'post_id' => $post_id, 'slug' => $updated->post_name, 'link' => get_permalink($post_id)];
        },
        'permission_callback' => function () { return current_user_can('edit_posts'); },
    ]);
});
