<?php
class VerifyTest extends TestCase
{
    public function test_verify(): void
    {
        $this->postJson('/api/verify', ['phone' => '09121112233', 'code' => '424242', 'nickname' => 'Sara']);
    }
}
