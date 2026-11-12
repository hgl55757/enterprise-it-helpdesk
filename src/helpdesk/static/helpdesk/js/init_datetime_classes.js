$(() => {
    $(".date-field").datepicker({dateFormat: 'yy-mm-dd'});
});
$(() => {
    $(".datetime-field").datepicker({dateFormat: 'yy-mm-dd 00:00:00'});
});
$(() => {
    // TODO：当前写法尚不能正常工作，需要完善实现。
    $(".time-field").tooltip="Time format 24hr: 00:00:00";
});