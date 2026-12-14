<?php
// Fixture for LeanQA's tests: an account and an invite code written in a seeder.
class AdminSeeder extends Seeder
{
    public function run(): void
    {
        User::create(['name' => 'Admin', 'phone' => '09121112233', 'is_super_admin' => true]);
        $user->referralCode()->create(['code' => 'INV42']);
    }
}
