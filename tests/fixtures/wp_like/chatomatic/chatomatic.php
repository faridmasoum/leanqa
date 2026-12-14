<?php
/**
 * Plugin Name: Chatomatic
 * Description: A chat widget on the public site and a React admin app. Test fixture for LeanQA.
 * Version: 1.0.0
 */

if (!defined('ABSPATH')) {
    exit;
}

define('CHATOMATIC_SLUG', 'chatomatic');

require_once __DIR__ . '/includes/class-admin.php';

add_shortcode('chatomatic_widget', 'chatomatic_render_widget');

add_action('rest_api_init', function () {
    register_rest_route('chatomatic/v1', '/admin/flow-ai/review', [
        'methods' => WP_REST_Server::CREATABLE,
        'callback' => 'chatomatic_review',
        'permission_callback' => fn() => current_user_can('manage_options'),
    ]);
    register_rest_route('chatomatic/v1', '/conversations/(?P<id>\d+)', [
        'methods' => 'GET',
        'callback' => 'chatomatic_conversation',
    ]);
});
