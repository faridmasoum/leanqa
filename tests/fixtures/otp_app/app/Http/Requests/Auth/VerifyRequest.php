<?php
class VerifyRequest extends FormRequest
{
    public function rules(): array
    {
        return [
            'phone' => ['required', 'string', 'regex:/^09\d{9}$/'],
            'code' => 'required|digits:6',
            'age' => ['nullable', 'integer', 'min:18', 'max:99'],
            'plan' => ['required', 'in:basic,pro'],
        ];
    }
}
