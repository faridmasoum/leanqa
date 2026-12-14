<?php

class Chatomatic_Admin
{
    private $slug = 'chatomatic';

    public function register_menu()
    {
        add_menu_page(
            __('Chatomatic', 'chatomatic'),
            __('Chatomatic', 'chatomatic'),
            'manage_options',
            CHATOMATIC_SLUG,
            [$this, 'render'],
            'dashicons-format-chat'
        );
        add_submenu_page($this->slug, __('Appearance', 'chatomatic'), __('Appearance', 'chatomatic'),
            'manage_options', 'chatomatic-appearance', [$this, 'render']);
        add_submenu_page($this->slug, __('Upgrade', 'chatomatic'), __('Upgrade', 'chatomatic'),
            'manage_options', 'chatomatic-upgrade', [$this, 'render']);
        add_submenu_page($this->slug, __('Setup wizard', 'chatomatic'), __('Setup wizard', 'chatomatic'),
            'manage_options', 'chatomatic-setup', [$this, 'render']);
        add_options_page('Chatomatic settings', 'Chatomatic', 'manage_options', 'chatomatic-settings', [$this, 'render']);
    }
}
